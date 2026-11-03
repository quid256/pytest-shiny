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
_GLOBAL_FLAGS_RE = re.compile(r"^\(\?[aiLmsux]+\)")
_UNKEYED = object()


class GoldenFileError(Exception):
    """Raised when a golden file is missing or does not match."""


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


def _golden_file_path(datadir: Path, node_name: str, name: str | None) -> Path:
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
    diff_levels: Sequence[str] | None = None,
):
    """Decorator form of ``@pytest.mark.golden_file``.

    Can be used as ``@golden_file``, ``@golden_file()``,
    ``@golden_file("part-two")``, or ``@golden_file(name="part-two")``.

    ``diff_levels`` is an optional ordered list of regexes used to align
    structured output before diffing. Each regex is matched at the start of a
    line, must contain exactly one capture group, and uses that group as the
    alignment key.
    """
    if callable(func):
        return pytest.mark.golden_file(name=name, diff_levels=diff_levels)(func)

    if func is not None:
        name = func

    def decorate(f):
        return pytest.mark.golden_file(name=name, diff_levels=diff_levels)(f)

    return decorate


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        "golden_file(name=None, diff_levels=None): capture stdout/stderr for the "
        "whole test and compare it with a golden file",
    )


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
    parser.addini(
        "shiny_failure_output_dir",
        "Directory (relative to the pytest root) where failed-test output is written. "
        "Set to an empty string to disable failure output files.",
        default=_DEFAULT_FAILURE_OUTPUT_DIR,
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
    """
    stage = request.config.getoption("--stage-golden") or request.config.getoption(
        "--regen-golden"
    )
    terminal_writer = (
        request.config.get_terminal_writer()
        if request.config.pluginmanager.hasplugin("terminalreporter")
        else None
    )

    @contextmanager
    def mgr(
        name: str | None = None, *, diff_levels: Sequence[str] | None = None
    ) -> Iterator[None]:
        to_file_path = _golden_file_path(original_datadir, request.node.name, name)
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

        def _print_diff(stored: str, computed: str) -> None:
            print("*" * 20 + " STORED " + "*" * 20)
            print(stored)
            print("*" * 20 + " COMPUTED " + "*" * 20)
            print(computed)
            print("*" * 20 + " DIFF " + "*" * 20)
            diff_string = _format_diff(stored, computed, diff_levels)
            print(_colorize_diff(diff_string, terminal_writer))

        baseline_blob = _index_blob(repo)
        if baseline_blob is None:
            if _is_gitignored(repo):
                raise GoldenFileError(
                    f"Golden file {to_file_path} is ignored by git; "
                    "golden files must be tracked by git"
                )

            _print_diff("", combined_output)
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
            _print_diff(baseline, combined_output)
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

        _write_golden_file(to_file_path, combined_bytes)

    return mgr


def _golden_file_marker_options(
    marker: Any,
) -> tuple[str | None, Sequence[str] | None]:
    if marker is None:
        return None, None
    name = marker.args[0] if marker.args else marker.kwargs.get("name")
    return name, marker.kwargs.get("diff_levels")


def pytest_collection_modifyitems(
    session: pytest.Session, config: pytest.Config, items: list[pytest.Item]
) -> None:
    """Reserve golden file paths for marked tests before any test runs."""
    for item in items:
        marker = item.get_closest_marker("golden_file")
        if marker is None:
            continue

        name, _diff_levels = _golden_file_marker_options(marker)
        item_path = getattr(item, "path", None) or item.fspath
        original_datadir = Path(item_path).with_suffix("")
        golden_path = _golden_file_path(original_datadir, item.name, name)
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
    name, diff_levels = _golden_file_marker_options(marker)
    with golden_file_fixture(name, diff_levels=diff_levels):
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


@pytest.hookimpl(tryfirst=True, hookwrapper=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo[None]):
    # Execute the default hook to get the test report object
    outcome = yield
    report: pytest.TestReport = outcome.get_result()

    output_dir = _failure_output_dir(item.session.config)
    if output_dir is None:
        return

    # Only extract streams if the test fails during the actual execution ('call') phase
    if report.when != "call":
        return

    # Sanitize the test name to use as a valid filename
    safe_nodeid: str = (
        item.nodeid.replace("::", "/").replace(":", "_").replace(".py", "") + ".md"
    ).removeprefix("tests/")
    test_path = output_dir / safe_nodeid

    if report.failed:
        # Create an output directory for failed test dumps if it doesn't exist
        test_path.parent.mkdir(exist_ok=True, parents=True)

        sections = {
            "TRACEBACK": report.longreprtext,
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


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    output_dir = _failure_output_dir(session.config)
    if output_dir is None or not output_dir.is_dir():
        return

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
