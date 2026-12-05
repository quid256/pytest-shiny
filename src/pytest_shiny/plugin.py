"""pytest plugin implementing stdout/stderr golden-file tests.

Typical usage::

    def test_something(golden_file):
        with golden_file():
            print("this output is compared against the golden file")

The golden file lives next to the test module, in a directory named after the
module (the same convention used by ``pytest-datadir``)::

    tests/test_something.py
    tests/test_something/test_something.txt

Golden files are tracked in git.  A successful test run writes the captured
output to the golden file and then compares it with the staged version.  The
test fails while the file has unstaged changes.  Pass ``--stage-golden`` to
stage golden files generated during the run.
"""

from __future__ import annotations

import contextlib
import difflib
import os
import re
import stat
import subprocess
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from io import StringIO
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from strip_ansi import strip_ansi

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

_DEFAULT_TERMINAL_WIDTH = "500"
_DEFAULT_FAILURE_OUTPUT_DIR = "tests/failure_outputs"
_DEFAULT_GOLDEN_STATUS_LETTER = "G"
_DEFAULT_GOLDEN_STATUS_CATEGORY = "golden mismatch"
_DEFAULT_GOLDEN_STATUS_WORD = "GOLDEN"
_DEFAULT_GOLDEN_STATUS_COLOR = "yellow"
_GOLDEN_FAILURE_PROPERTY = "pytest-shiny.golden-failure"
_GOLDEN_FILE_PROPERTY = "pytest-shiny.golden-file"
_GOLDEN_MESSAGE_PROPERTY = "pytest-shiny.golden-message"
_GOLDEN_CONTEXT_PROPERTY = "pytest-shiny.golden-context"
_GOLDEN_DIFF_PROPERTY = "pytest-shiny.golden-diff"
_GLOBAL_FLAGS_RE = re.compile(r"^\(\?[aiLmsux]+\)")
_UNKEYED = object()
_TERMINAL_COLORS = frozenset(
    {
        "black",
        "red",
        "green",
        "yellow",
        "blue",
        "purple",
        "cyan",
        "white",
        "bold",
        "lightgray",
        "darkgray",
        "underline",
    }
)


class GoldenFileError(Exception):
    """Raised when a golden file is missing or does not match."""


@dataclass(frozen=True)
class _GoldenStatus:
    category: str
    letter: str
    word: str
    color: str | None


@dataclass(frozen=True)
class _GoldenReprCrash:
    message: str

    def __str__(self) -> str:
        return self.message


@dataclass(frozen=True)
class _GoldenFailureRepr:
    """Concise replacement for a golden failure traceback."""

    message: str
    context: str | None = None
    diff: str | None = None

    @property
    def reprcrash(self) -> _GoldenReprCrash:
        return _GoldenReprCrash(self.message)

    def toterminal(self, out: Any) -> None:
        out.line(self.message)
        if self.context:
            out.line("")
            out.line(self.context)
        if self.diff:
            out.line("")
            out.line(_colorize_diff(self.diff, out))

    def __str__(self) -> str:
        parts = [self.message]
        if self.context:
            parts.extend(("", self.context))
        if self.diff:
            parts.extend(("", self.diff))
        return "\n".join(parts)


@dataclass(frozen=True)
class _GitRepo:
    root: Path
    relative_path: Path

    @property
    def pathspec(self) -> str:
        return self.relative_path.as_posix()


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    try:
        return subprocess.run(
            ["git", "-C", os.fspath(cwd), *args],
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    except FileNotFoundError as exc:
        raise GoldenFileError(
            "Golden files require git, but the git executable was not found"
        ) from exc


def _raise_git_error(action: str, result: subprocess.CompletedProcess[bytes]) -> None:
    stderr = result.stderr.decode("utf-8", "replace").strip()
    raise GoldenFileError(
        f"{action} failed (git exited with {result.returncode}): {stderr}"
    )


def _nearest_existing_dir(path: Path) -> Path:
    current = path
    while not current.exists() and current != current.parent:
        current = current.parent
    return current if current.is_dir() else current.parent


def _check_golden_attributes(repo_root: Path, relative_path: Path) -> None:
    """Reject git attributes that would stop index bytes matching worktree bytes."""
    result = _git(
        repo_root,
        "check-attr",
        "-z",
        "filter",
        "working-tree-encoding",
        "eol",
        "--",
        relative_path.as_posix(),
    )
    if result.returncode != 0:
        _raise_git_error(
            f"Could not inspect git attributes for {relative_path.as_posix()}",
            result,
        )

    parts = result.stdout.split(b"\0")
    for index in range(0, len(parts) - 2, 3):
        _path, attribute, value = parts[index : index + 3]
        decoded_attribute = os.fsdecode(attribute)
        decoded_value = os.fsdecode(value)
        if decoded_attribute == "eol" and decoded_value != "crlf":
            continue
        if decoded_value not in {"unspecified", "unset"}:
            raise GoldenFileError(
                "Golden files do not support git filters, working-tree "
                "encodings, or CRLF conversion "
                f"(attribute {decoded_attribute}={decoded_value} "
                f"for {relative_path.as_posix()})"
            )


def _repo_for_path(path: Path) -> _GitRepo:
    start = _nearest_existing_dir(path.parent)

    bare = _git(start, "rev-parse", "--is-bare-repository")
    if bare.returncode == 0 and bare.stdout.strip() == b"true":
        raise GoldenFileError(
            f"Golden files are not supported in a bare git repository: {start}"
        )

    top = _git(start, "rev-parse", "--show-toplevel")
    if top.returncode != 0:
        _raise_git_error(
            f"Golden files require a git work tree containing {start}", top
        )

    root = Path(os.fsdecode(top.stdout.strip())).resolve()
    try:
        relative_path = path.resolve().relative_to(root)
    except ValueError as exc:
        raise GoldenFileError(
            f"Golden file {path} is outside the git work tree {root}"
        ) from exc

    _check_golden_attributes(root, relative_path)
    return _GitRepo(root=root, relative_path=relative_path)


def _is_gitignored(repo: _GitRepo) -> bool:
    result = _git(repo.root, "check-ignore", "-q", "--", repo.pathspec)
    if result.returncode == 0:
        return True
    if result.returncode == 1:
        return False
    _raise_git_error(f"Could not check whether {repo.relative_path} is ignored", result)
    raise AssertionError("unreachable")


def _index_blob(repo: _GitRepo) -> bytes | None:
    """Return the staged blob for the golden file, or None if it is not tracked."""
    unmerged = _git(repo.root, "ls-files", "-u", "-z", "--", repo.pathspec)
    if unmerged.returncode != 0:
        _raise_git_error(f"Could not inspect the index for {repo.relative_path}", unmerged)
    if unmerged.stdout:
        raise GoldenFileError(
            f"Golden file {repo.relative_path} has unresolved merge conflicts"
        )

    result = _git(repo.root, "ls-files", "-s", "-z", "--", repo.pathspec)
    if result.returncode != 0:
        _raise_git_error(f"Could not inspect the index for {repo.relative_path}", result)

    entries = [entry for entry in result.stdout.split(b"\0") if entry]
    if not entries:
        return None
    if len(entries) != 1:
        raise GoldenFileError(
            f"Golden file {repo.relative_path} has multiple index entries"
        )

    metadata, separator, _path = entries[0].partition(b"\t")
    if not separator:
        raise GoldenFileError(
            f"Could not parse the index entry for {repo.relative_path}"
        )

    mode, object_id, stage = metadata.split()
    if stage != b"0":
        raise GoldenFileError(
            f"Golden file {repo.relative_path} has unresolved merge conflicts"
        )
    if mode == b"120000":
        raise GoldenFileError(
            f"Golden file {repo.relative_path} is a symlink; symlinks are not supported"
        )
    if set(object_id) == {ord("0")}:
        raise GoldenFileError(
            f"Golden file {repo.relative_path} has an intent-to-add index entry; "
            "stage its contents with git add"
        )

    blob = _git(repo.root, "cat-file", "blob", os.fsdecode(object_id))
    if blob.returncode != 0:
        _raise_git_error(f"Could not read the staged version of {repo.relative_path}", blob)
    if blob.stdout.startswith(b"version https://git-lfs.github.com/spec/v1\n"):
        raise GoldenFileError(
            f"Golden file {repo.relative_path} is stored with git-lfs; "
            "git-lfs is not supported for golden files"
        )
    return blob.stdout


def _decode_golden(blob: bytes, description: str) -> str:
    try:
        return blob.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise GoldenFileError(
            f"{description} is not valid UTF-8; golden files must be UTF-8 text"
        ) from exc


def _write_golden_file(path: Path, data: bytes) -> None:
    try:
        current = path.read_bytes()
        existing_mode = stat.S_IMODE(path.stat().st_mode)
    except FileNotFoundError:
        current = None
        existing_mode = None
    except OSError as exc:
        raise GoldenFileError(f"Could not read golden file {path}: {exc}") from exc

    if current == data:
        return

    if existing_mode is None:
        current_umask = os.umask(0)
        os.umask(current_umask)
        existing_mode = 0o666 & ~current_umask

    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(
            prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
        )
        try:
            with os.fdopen(fd, "wb") as temp_file:
                temp_file.write(data)
            os.chmod(temp_name, existing_mode)
            os.replace(temp_name, path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(temp_name)
            raise
    except OSError as exc:
        raise GoldenFileError(f"Could not write golden file {path}: {exc}") from exc


def _stage_golden_file(repo: _GitRepo) -> None:
    result = _git(repo.root, "add", "--", repo.pathspec)
    if result.returncode != 0:
        _raise_git_error(f"Could not stage golden file {repo.relative_path}", result)


def _canonicalize_golden_output(text: str) -> str:
    """Use LF line endings and exactly one trailing newline for non-empty text."""
    text = text.replace("\r\n", "\n")
    if not text:
        return ""
    return text.rstrip("\n") + "\n"


def _golden_file_path(
    datadir: Path,
    node_name: str,
    name: str | None,
    path: str | os.PathLike[str] | None = None,
) -> Path:
    if path is not None:
        if name is not None:
            raise TypeError("golden_file() accepts either name= or path=, not both")
        explicit_path = Path(path)
        if explicit_path.is_absolute():
            return explicit_path
        return datadir / explicit_path

    suffix = f"-{name}" if name else ""
    return datadir / f"{node_name}{suffix}.txt"


def _register_golden_path(session: pytest.Session, path: Path, nodeid: str) -> None:
    registry: dict[Path, str] | None = getattr(session, "_shiny_golden_paths", None)
    if registry is None:
        registry = {}
        session._shiny_golden_paths = registry  # type: ignore[attr-defined]

    key = path.resolve()
    previous = registry.get(key)
    if previous is not None and previous != nodeid:
        raise GoldenFileError(
            f"Duplicate golden file {path}: used by more than one test: "
            f"{previous!r} and {nodeid!r}"
        )
    registry[key] = nodeid


def _mark_golden_failure(
    report: pytest.TestReport, path: Path | None, failure_repr: _GoldenFailureRepr
) -> None:
    """Attach machine-readable metadata to a golden-file failure report."""
    report._pytest_shiny_golden_failure = True  # type: ignore[attr-defined]
    report._shiny_golden_failure = True  # type: ignore[attr-defined]
    report.user_properties.append((_GOLDEN_FAILURE_PROPERTY, True))
    report.user_properties.append((_GOLDEN_MESSAGE_PROPERTY, failure_repr.message))
    if failure_repr.context is not None:
        report.user_properties.append(
            (_GOLDEN_CONTEXT_PROPERTY, failure_repr.context)
        )
    if failure_repr.diff is not None:
        report.user_properties.append((_GOLDEN_DIFF_PROPERTY, failure_repr.diff))
    if path is not None:
        report._pytest_shiny_golden_path = path  # type: ignore[attr-defined]
        report._shiny_golden_path = path  # type: ignore[attr-defined]
        report.user_properties.append((_GOLDEN_FILE_PROPERTY, os.fspath(path)))


def _golden_failure_repr_from_report(
    report: pytest.TestReport,
) -> _GoldenFailureRepr | None:
    """Reconstruct a golden failure repr from serialized report metadata."""
    if isinstance(report.longrepr, _GoldenFailureRepr):
        return report.longrepr

    properties = dict(getattr(report, "user_properties", ()))
    message = properties.get(_GOLDEN_MESSAGE_PROPERTY)
    if message is None:
        return None
    return _GoldenFailureRepr(
        str(message),
        context=properties.get(_GOLDEN_CONTEXT_PROPERTY),
        diff=properties.get(_GOLDEN_DIFF_PROPERTY),
    )


def is_golden_failure(report: pytest.TestReport) -> bool:
    """Return whether *report* is a golden-file failure raised by this plugin.

    The flag is carried in ``report.user_properties`` so it survives
    serialization under pytest-xdist.  ``report`` may also be any object with
    similar attributes; reports that are not golden failures return ``False``.
    """
    if getattr(report, "_pytest_shiny_golden_failure", False) or getattr(
        report, "_shiny_golden_failure", False
    ):
        return True

    for name, value in getattr(report, "user_properties", ()):
        if name == _GOLDEN_FAILURE_PROPERTY:
            return value is True or str(value).lower() in {"1", "true", "yes"}
    return False


def _golden_path_from_report(report: pytest.TestReport) -> str | None:
    path = getattr(report, "_pytest_shiny_golden_path", None) or getattr(
        report, "_shiny_golden_path", None
    )
    if path is not None:
        return os.fspath(path)

    for name, value in getattr(report, "user_properties", ()):
        if name == _GOLDEN_FILE_PROPERTY:
            return str(value)
    return None


def _golden_no_write(config: pytest.Config) -> bool:
    return bool(
        config.getoption("golden_no_write")
        or config.getini("shiny_golden_no_write")
    )


def _golden_show_stored_computed(config: pytest.Config) -> bool:
    return bool(
        config.getoption("golden_show_stored_computed")
        or config.getini("shiny_golden_show_stored_computed")
    )


def _golden_status_config(config: pytest.Config) -> _GoldenStatus | None:
    if config.getoption("no_golden_status") or not config.getini(
        "shiny_golden_status"
    ):
        return None

    def value(option: str, ini: str, default: str) -> str:
        return config.getoption(option) or config.getini(ini) or default

    category = value(
        "golden_status_category",
        "shiny_golden_status_category",
        _DEFAULT_GOLDEN_STATUS_CATEGORY,
    )
    letter = value(
        "golden_status_letter",
        "shiny_golden_status_letter",
        _DEFAULT_GOLDEN_STATUS_LETTER,
    )
    word = value(
        "golden_status_word",
        "shiny_golden_status_word",
        _DEFAULT_GOLDEN_STATUS_WORD,
    )
    color = value(
        "golden_status_color",
        "shiny_golden_status_color",
        _DEFAULT_GOLDEN_STATUS_COLOR,
    ).lower()
    if color in {"none", "off"}:
        color = None
    if color is not None and color not in _TERMINAL_COLORS:
        raise pytest.UsageError(
            f"Unknown golden status color {color!r}; choose one of: "
            f"{', '.join(sorted(_TERMINAL_COLORS))}, or 'none'"
        )

    if not category or not letter or not word:
        return None
    return _GoldenStatus(category=category, letter=letter, word=word, color=color)


def _golden_markup(status: _GoldenStatus, *, bold: bool = False) -> dict[str, bool]:
    markup = {"bold": True} if bold else {}
    if status.color is not None:
        markup[status.color] = True
    return markup


def _pluralize_category(count: int, noun: str) -> str:
    if count == 1:
        return noun
    if noun.endswith(("s", "x", "z", "ch", "sh")):
        return f"{noun}es"
    if len(noun) > 1 and noun.endswith("y") and noun[-2] not in "aeiou":
        return f"{noun[:-1]}ies"
    return f"{noun}s"


def _anchor_pattern(pattern: str) -> str:
    """Require a diff-level regex to start matching at a line start."""
    flags = ""
    rest = pattern
    while match := _GLOBAL_FLAGS_RE.match(rest):
        flags += match.group(0)
        rest = rest[match.end() :]
    return f"{flags}^(?:{rest})"


def _compile_diff_levels(diff_levels: Sequence[str]) -> list[re.Pattern[str]]:
    compiled: list[re.Pattern[str]] = []
    for level in diff_levels:
        if not isinstance(level, str):
            raise TypeError("diff_levels entries must be regex strings")

        pattern = re.compile(_anchor_pattern(level), re.MULTILINE)
        if pattern.groups != 1:
            raise ValueError(
                f"diff level {level!r} must contain exactly one capture group"
            )
        compiled.append(pattern)
    return compiled


def _split_diff_segments(
    text: str, pattern: re.Pattern[str]
) -> list[tuple[Any, str]]:
    """Split text into chunks that each start at a line-start regex match."""
    matches = list(pattern.finditer(text))
    if not matches:
        return [((_UNKEYED, text), text)] if text else []

    segments: list[tuple[Any, str]] = []
    if matches[0].start() > 0:
        leading = text[: matches[0].start()]
        segments.append(((_UNKEYED, leading), leading))

    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        segments.append((match.group(1), text[match.start() : end]))

    return segments


def _line_diff(stored: str, computed: str) -> list[str]:
    """Render a normal line diff with no headers or hunk markers."""
    old_lines = stored.splitlines()
    new_lines = computed.splitlines()
    matcher = difflib.SequenceMatcher(None, old_lines, new_lines, autojunk=False)

    output: list[str] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            output.extend(f" {line}" for line in old_lines[i1:i2])
        elif tag == "delete":
            output.extend(f"-{line}" for line in old_lines[i1:i2])
        elif tag == "insert":
            output.extend(f"+{line}" for line in new_lines[j1:j2])
        else:
            output.extend(f"-{line}" for line in old_lines[i1:i2])
            output.extend(f"+{line}" for line in new_lines[j1:j2])
    return output


def _structured_diff(
    stored: str, computed: str, diff_levels: Sequence[re.Pattern[str]]
) -> list[str]:
    """Diff text by recursively aligning regex-delimited record chunks."""
    if not diff_levels:
        return _line_diff(stored, computed)

    pattern, remaining_levels = diff_levels[0], diff_levels[1:]
    old_segments = _split_diff_segments(stored, pattern)
    new_segments = _split_diff_segments(computed, pattern)
    matcher = difflib.SequenceMatcher(
        None,
        [key for key, _ in old_segments],
        [key for key, _ in new_segments],
        autojunk=False,
    )

    output: list[str] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            for (_, old_text), (_, new_text) in zip(
                old_segments[i1:i2], new_segments[j1:j2]
            ):
                if old_text == new_text:
                    output.extend(f" {line}" for line in old_text.splitlines())
                else:
                    output.extend(
                        _structured_diff(old_text, new_text, remaining_levels)
                    )
        elif tag == "delete":
            for _, old_text in old_segments[i1:i2]:
                output.extend(f"-{line}" for line in old_text.splitlines())
        elif tag == "insert":
            for _, new_text in new_segments[j1:j2]:
                output.extend(f"+{line}" for line in new_text.splitlines())
        else:
            old_block = "".join(text for _, text in old_segments[i1:i2])
            new_block = "".join(text for _, text in new_segments[j1:j2])
            output.extend(_structured_diff(old_block, new_block, remaining_levels))

    return output


def _format_diff(
    stored: str, computed: str, diff_levels: Sequence[str] | None
) -> str:
    if not diff_levels:
        return "\n".join(
            difflib.unified_diff(
                stored.splitlines(),
                computed.splitlines(),
                fromfile="STORED",
                tofile="COMPUTED",
                n=100,
                lineterm="",
            )
        )

    compiled_levels = _compile_diff_levels(diff_levels)
    lines = ["--- STORED", "+++ COMPUTED"]
    lines.extend(_structured_diff(stored, computed, compiled_levels))
    return "\n".join(lines)


def _colorize_diff(diff: str, terminal_writer: Any | None) -> str:
    """Apply pytest's terminal color settings to a rendered diff."""
    if terminal_writer is None:
        return diff

    colored_lines: list[str] = []
    for line in diff.splitlines():
        if line in {"--- STORED", "+++ COMPUTED"}:
            colored_lines.append(terminal_writer.markup(line, bold=True))
        elif line.startswith("@@"):
            colored_lines.append(terminal_writer.markup(line, cyan=True))
        elif line.startswith("+"):
            colored_lines.append(terminal_writer.markup(line, green=True))
        elif line.startswith("-"):
            colored_lines.append(terminal_writer.markup(line, red=True))
        else:
            colored_lines.append(line)
    return "\n".join(colored_lines)


def golden_file(
    func=None,
    *,
    name: str | None = None,
    path: str | os.PathLike[str] | None = None,
    diff_levels: Sequence[str] | None = None,
):
    """Decorator form of ``@pytest.mark.golden_file``.

    Can be used as ``@golden_file``, ``@golden_file()``,
    ``@golden_file("part-two")``, ``@golden_file(name="part-two")``, or
    ``@golden_file(path="group/case.txt")``.

    ``diff_levels`` is an optional ordered list of regexes used to align
    structured output before diffing. Each regex is matched at the start of a
    line, must contain exactly one capture group, and uses that group as the
    alignment key.
    """
    if callable(func):
        return pytest.mark.golden_file(
            name=name, path=path, diff_levels=diff_levels
        )(func)

    if func is not None:
        if name is not None or path is not None:
            raise TypeError("golden_file() accepts either name= or path=, not both")
        name = func

    def decorate(f):
        return pytest.mark.golden_file(
            name=name, path=path, diff_levels=diff_levels
        )(f)

    return decorate


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        "golden_file(name=None, path=None, diff_levels=None): capture "
        "stdout/stderr for the whole test and compare it with a golden file",
    )
    if _golden_no_write(config) and (
        config.getoption("--stage-golden") or config.getoption("--regen-golden")
    ):
        raise pytest.UsageError(
            "--golden-no-write cannot be combined with --stage-golden/--regen-golden"
        )
    _golden_status_config(config)


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("golden files")
    group.addoption(
        "--stage-golden",
        action="store_true",
        default=False,
        help="Stage golden files generated or updated during this run",
    )
    group.addoption(
        "--regen-golden",
        action="store_true",
        default=False,
        help="Deprecated alias for --stage-golden",
    )
    group.addoption(
        "--golden-no-write",
        action="store_true",
        default=False,
        help="Compare against the staged golden file without writing the worktree",
    )
    group.addoption(
        "--golden-show-stored-computed",
        action="store_true",
        default=False,
        help="Also print the full STORED and COMPUTED outputs before the diff",
    )
    group.addoption(
        "--no-golden-status",
        action="store_true",
        default=False,
        help="Report golden failures as ordinary test failures",
    )
    group.addoption(
        "--golden-status-letter",
        default=None,
        metavar="LETTER",
        help="Progress letter for golden failures (default: G)",
    )
    group.addoption(
        "--golden-status-category",
        default=None,
        metavar="CATEGORY",
        help="Singular summary category for golden failures",
    )
    group.addoption(
        "--golden-status-word",
        default=None,
        metavar="WORD",
        help="Verbose status word for golden failures (default: GOLDEN)",
    )
    group.addoption(
        "--golden-status-color",
        default=None,
        metavar="COLOR",
        help="Terminal color for golden failures (default: yellow; use 'none' to disable)",
    )
    parser.addini(
        "shiny_failure_output_dir",
        "Directory (relative to the pytest root) where failed-test output is written. "
        "Set to an empty string to disable failure output files.",
        default=_DEFAULT_FAILURE_OUTPUT_DIR,
    )
    parser.addini(
        "shiny_golden_no_write",
        "Do not write worktree golden files; only compare against the staged version.",
        type="bool",
        default=False,
    )
    parser.addini(
        "shiny_golden_show_stored_computed",
        "Also print the full STORED and COMPUTED outputs before the diff.",
        type="bool",
        default=False,
    )
    parser.addini(
        "shiny_golden_status",
        "Give golden-file failures their own progress status and summary category.",
        type="bool",
        default=True,
    )
    parser.addini(
        "shiny_golden_status_letter",
        "Progress letter for golden-file failures (default: G).",
        default=_DEFAULT_GOLDEN_STATUS_LETTER,
    )
    parser.addini(
        "shiny_golden_status_category",
        "Singular summary category for golden-file failures.",
        default=_DEFAULT_GOLDEN_STATUS_CATEGORY,
    )
    parser.addini(
        "shiny_golden_status_word",
        "Verbose status word for golden-file failures.",
        default=_DEFAULT_GOLDEN_STATUS_WORD,
    )
    parser.addini(
        "shiny_golden_status_color",
        "Terminal color for golden-file failures (default: yellow; 'none' disables).",
        default=_DEFAULT_GOLDEN_STATUS_COLOR,
    )


@pytest.fixture(autouse=True)
def _shiny_terminal_width(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep terminal-dependent output stable across environments."""
    monkeypatch.setenv("COLUMNS", _DEFAULT_TERMINAL_WIDTH)


@pytest.fixture(name="golden_file")
def _golden_file_fixture(
    request: pytest.FixtureRequest,
    original_datadir: Path,
):
    """Capture stdout/stderr and check it against the staged golden file.

    The fixture returns a context manager.  The golden file name is the test
    name, optionally suffixed with ``-<name>`` when the context manager is
    called with a name::

        with golden_file():
            ...

        with golden_file("part-two"):
            ...

    The first form uses ``<test_name>.txt``; the second uses
    ``<test_name>-part-two.txt``.

    ``diff_levels`` can be passed to customize how the diff is aligned.

    Pass ``path=`` to override the derived golden path.  Relative paths are
    resolved against the test module's datadir; absolute paths are used as-is
    and must still be inside the git work tree.
    """
    stage = request.config.getoption("--stage-golden") or request.config.getoption(
        "--regen-golden"
    )
    no_write = _golden_no_write(request.config)
    show_stored_computed = _golden_show_stored_computed(request.config)

    @contextmanager
    def mgr(
        name: str | None = None,
        *,
        path: str | os.PathLike[str] | None = None,
        diff_levels: Sequence[str] | None = None,
    ) -> Iterator[None]:
        to_file_path = _golden_file_path(
            original_datadir, request.node.name, name, path
        )
        rendered_context: str | None = None
        rendered_diff: str | None = None
        try:
            _register_golden_path(request.session, to_file_path, request.node.nodeid)
            repo = _repo_for_path(to_file_path)

            out_buffer = StringIO()
            err_buffer = StringIO()

            _DNE = object()

            cur_cols = os.environ.get("COLUMNS", _DNE)
            os.environ["COLUMNS"] = _DEFAULT_TERMINAL_WIDTH
            try:
                with (
                    contextlib.redirect_stdout(out_buffer),
                    contextlib.redirect_stderr(err_buffer),
                ):
                    yield
            except BaseException:
                print(">>>> FAILED WHILE ATTEMPTING TO GET STDOUT FOR GOLDEN FILE TEST")
                print("STDOUT:")
                print(out_buffer.getvalue())
                print("STDERR:")
                print(err_buffer.getvalue())
                print("<<<<")
                raise
            finally:
                if cur_cols is _DNE:
                    del os.environ["COLUMNS"]
                else:
                    os.environ["COLUMNS"] = cur_cols  # type: ignore[assignment]

            out = out_buffer.getvalue()
            err = err_buffer.getvalue()
            if not err.strip():
                combined_output = out
            else:
                combined_output = f"STDOUT:\n{out}\n\nSTDERR:\n{err}"
            combined_output = _canonicalize_golden_output(combined_output)
            combined_bytes = combined_output.encode("utf-8")

            def _render_diff(stored: str, computed: str) -> None:
                nonlocal rendered_context, rendered_diff
                if show_stored_computed:
                    rendered_context = "\n".join(
                        (
                            "*" * 20 + " STORED " + "*" * 20,
                            stored,
                            "*" * 20 + " COMPUTED " + "*" * 20,
                            computed,
                        )
                    )
                    rendered_diff = "\n".join(
                        (
                            "*" * 20 + " DIFF " + "*" * 20,
                            _format_diff(stored, computed, diff_levels),
                        )
                    )
                else:
                    rendered_diff = _format_diff(stored, computed, diff_levels)

            baseline_blob = _index_blob(repo)
            if baseline_blob is None:
                if _is_gitignored(repo):
                    raise GoldenFileError(
                        f"Golden file {to_file_path} is ignored by git; "
                        "golden files must be tracked by git"
                    )

                _render_diff("", combined_output)
                if no_write:
                    raise GoldenFileError(
                        "Golden file didn't exist in git's index and "
                        "--golden-no-write is set; it was not generated: "
                        f"{to_file_path}. Run without --golden-no-write to create it."
                    )

                _write_golden_file(to_file_path, combined_bytes)
                if stage:
                    _stage_golden_file(repo)
                    raise GoldenFileError(
                        "Golden file didn't exist in git's index; generated and "
                        f"staged it (it is not tracked by git): {to_file_path}"
                    )
                raise GoldenFileError(
                    "Golden file didn't exist in git's index; generated it "
                    f"(it is not tracked by git): {to_file_path}. "
                    f"Stage it with: git add {to_file_path}"
                )

            baseline = _decode_golden(
                baseline_blob, f"Staged golden file {repo.relative_path}"
            )
            if baseline != combined_output:
                _render_diff(baseline, combined_output)
                if no_write:
                    raise GoldenFileError(
                        "Golden file didn't match its staged version: "
                        f"{to_file_path}. --golden-no-write is set, so the "
                        "worktree file was left unchanged."
                    )

                _write_golden_file(to_file_path, combined_bytes)
                if stage:
                    _stage_golden_file(repo)
                    raise GoldenFileError(
                        "Golden file didn't match its staged version. Updated golden "
                        f"file and staged the new version: {to_file_path}"
                    )
                raise GoldenFileError(
                    f"Golden file didn't match its staged version: {to_file_path}. "
                    f"Stage it with: git add {to_file_path}"
                )

            if not no_write:
                _write_golden_file(to_file_path, combined_bytes)
        except GoldenFileError as exc:
            if getattr(exc, "_shiny_golden_path", None) is None:
                exc._shiny_golden_path = to_file_path  # type: ignore[attr-defined]
            if rendered_context is not None:
                exc._shiny_golden_context = rendered_context  # type: ignore[attr-defined]
            if rendered_diff is not None:
                exc._shiny_golden_diff = rendered_diff  # type: ignore[attr-defined]
            raise

    return mgr


def _golden_file_marker_options(
    marker: Any,
) -> tuple[str | None, str | os.PathLike[str] | None, Sequence[str] | None]:
    if marker is None:
        return None, None, None
    name = marker.args[0] if marker.args else marker.kwargs.get("name")
    path = marker.kwargs.get("path")
    if name is not None and path is not None:
        raise pytest.UsageError(
            "golden_file marker accepts either name= or path=, not both"
        )
    return name, path, marker.kwargs.get("diff_levels")


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(
    session: pytest.Session, config: pytest.Config, items: list[pytest.Item]
) -> None:
    """Reserve golden file paths and failure outputs before any test runs."""
    expected_failure_paths: set[Path] | None = getattr(
        session, "_shiny_expected_failure_paths", None
    )
    if expected_failure_paths is None:
        expected_failure_paths = set()
        session._shiny_expected_failure_paths = expected_failure_paths  # type: ignore[attr-defined]

    for item in items:
        expected_failure_paths.add(_failure_output_relpath(item.nodeid))
        marker = item.get_closest_marker("golden_file")
        if marker is None:
            continue

        name, path, _diff_levels = _golden_file_marker_options(marker)
        item_path = getattr(item, "path", None) or item.fspath
        original_datadir = Path(item_path).with_suffix("")
        golden_path = _golden_file_path(original_datadir, item.name, name, path)
        try:
            _register_golden_path(session, golden_path, item.nodeid)
        except GoldenFileError as exc:
            raise pytest.UsageError(str(exc)) from exc


def pytest_runtest_setup(item: pytest.Item) -> None:
    """Make sure the golden_file fixture is available for marked tests."""
    if item.get_closest_marker("golden_file") is None:
        return
    if not hasattr(item, "fixturenames"):
        return
    if "golden_file" not in item.fixturenames:
        item.fixturenames.append("golden_file")


@pytest.hookimpl(wrapper=True)
def pytest_runtest_call(item: pytest.Item):
    """Wrap the entire test body when it is marked with ``golden_file``."""
    marker = item.get_closest_marker("golden_file")
    if marker is None:
        return (yield)

    golden_file_fixture = item.funcargs["golden_file"]
    name, path, diff_levels = _golden_file_marker_options(marker)
    with golden_file_fixture(name, path=path, diff_levels=diff_levels):
        return (yield)


def _normalize(text: str) -> str:
    text = strip_ansi(text)

    for i in range(3, 10):
        if ("`" * i) not in text:
            break

    barrier = "`" * i
    return f"{barrier}\n{text}\n{barrier}"


def _failure_output_dir(config: pytest.Config) -> Path | None:
    configured = config.getini("shiny_failure_output_dir")
    if not configured:
        return None

    path = Path(configured)
    if not path.is_absolute():
        path = config.rootpath / path
    return path


def _failure_output_relpath(nodeid: str) -> Path:
    return Path(
        (
            nodeid.replace("::", "/").replace(":", "_").replace(".py", "") + ".md"
        ).removeprefix("tests/")
    )


@pytest.hookimpl(wrapper=True)
def pytest_make_collect_report(collector: pytest.Collector):
    report = yield
    if report is not None and report.failed:
        collector.session._shiny_collection_failed = True  # type: ignore[attr-defined]
    return report


@pytest.hookimpl(tryfirst=True, hookwrapper=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo[None]):
    # Execute the default hook to get the test report object
    outcome = yield
    report: pytest.TestReport = outcome.get_result()

    if report.when == "call" and report.failed:
        excinfo = getattr(call, "excinfo", None)
        exc = excinfo.value if excinfo is not None else None
        if isinstance(exc, GoldenFileError):
            path = getattr(exc, "_shiny_golden_path", None)
            failure_repr = _GoldenFailureRepr(
                str(exc),
                context=getattr(exc, "_shiny_golden_context", None),
                diff=getattr(exc, "_shiny_golden_diff", None),
            )
            _mark_golden_failure(
                report,
                Path(path) if path is not None else None,
                failure_repr,
            )
            report.longrepr = failure_repr

    output_dir = _failure_output_dir(item.session.config)
    if output_dir is None:
        return

    # Only extract streams if the test fails during the actual execution ('call') phase
    if report.when != "call":
        return

    test_path = output_dir / _failure_output_relpath(item.nodeid)

    if report.failed:
        # Create an output directory for failed test dumps if it doesn't exist
        test_path.parent.mkdir(exist_ok=True, parents=True)

        golden_failure = is_golden_failure(report)
        sections = {
            "GOLDEN FILE" if golden_failure else "TRACEBACK": report.longreprtext,
        }
        if report.capstdout:
            sections["STDOUT"] = report.capstdout
        if report.capstderr:
            sections["STDERR"] = report.capstderr

        full_contents = "\n\n".join(
            f"# {' ' + name + ' ':*^50}\n\n{_normalize(contents)}"
            for name, contents in sections.items()
        )

        test_path.write_text(full_contents)
    else:
        if test_path.is_file():
            test_path.unlink()


@pytest.hookimpl(trylast=True)
def pytest_runtest_logreport(report: pytest.TestReport) -> None:
    """Restore the colored golden failure repr after xdist serialization."""
    if not is_golden_failure(report):
        return
    failure_repr = _golden_failure_repr_from_report(report)
    if failure_repr is not None:
        report.longrepr = failure_repr


@pytest.hookimpl(tryfirst=True)
def pytest_report_teststatus(
    report: pytest.TestReport, config: pytest.Config
) -> tuple[str, str, tuple[str, dict[str, bool]]] | None:
    """Report golden-file failures with their own progress status."""
    if not is_golden_failure(report):
        return None

    status = _golden_status_config(config)
    if status is None:
        return None
    return status.category, status.letter, (
        status.word,
        _golden_markup(status),
    )


def pytest_terminal_summary(
    terminalreporter: pytest.TerminalReporter,
    exitstatus: int,
    config: pytest.Config,
) -> None:
    """List golden failures separately and render their tracebacks."""
    status = _golden_status_config(config)
    if status is None or getattr(terminalreporter, "no_summary", False):
        return

    reports = terminalreporter.stats.get(status.category, [])
    if not reports:
        return

    count = len(reports)
    heading_markup = _golden_markup(status, bold=True)
    line_markup = _golden_markup(status)
    terminalreporter.write_sep(
        "=", _pluralize_category(count, status.category), **heading_markup
    )
    for report in reports:
        path = _golden_path_from_report(report)
        suffix = f": {path}" if path else ""
        terminalreporter.write_line(
            f"{status.word} {report.nodeid}{suffix}", **line_markup
        )

    if config.option.tbstyle != "no":
        for report in reports:
            terminalreporter.write_sep(
                "_",
                terminalreporter._getfailureheadline(report),  # type: ignore[attr-defined]
                **heading_markup,
            )
            terminalreporter._outrep_summary(report)  # type: ignore[attr-defined]
            terminalreporter._handle_teardown_sections(report.id)  # type: ignore[attr-defined]

    # pytest only pluralizes a few built-in category names.  Rename the stats
    # bucket to an explicitly pluralized one so the final summary line reads
    # "1 golden mismatch" / "2 golden mismatches" for the default category.
    plural_category = _pluralize_category(count, status.category)
    if plural_category != status.category:
        terminalreporter.stats[plural_category] = reports
        del terminalreporter.stats[status.category]
        terminalreporter._known_types = None  # type: ignore[attr-defined]


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    output_dir = _failure_output_dir(session.config)
    if output_dir is None or not output_dir.is_dir():
        return

    is_worker = hasattr(session.config, "workerinput")
    if (
        not is_worker
        and not session.config.option.collectonly
        and not getattr(session, "_shiny_collection_failed", False)
    ):
        expected = getattr(session, "_shiny_expected_failure_paths", None)
        if expected is not None:
            for stale_path in output_dir.rglob("*.md"):
                relative_path = stale_path.relative_to(output_dir)
                if relative_path not in expected:
                    stale_path.unlink()

    unlink_count = 0

    def _unlink_if_empty(dir: Path) -> bool:
        nonlocal unlink_count

        can_unlink = True
        for child in dir.iterdir():
            if child.is_dir():
                if not _unlink_if_empty(child):
                    can_unlink = False
            else:
                can_unlink = False

        if can_unlink:
            dir.rmdir()
            unlink_count += 1
            return True
        else:
            return False

    _unlink_if_empty(output_dir)
    if unlink_count:
        print(f"Deleted {unlink_count} empty test failure output dirs")
