from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

# ---------------------------------------------------------------------------
# Git helpers
# ---------------------------------------------------------------------------


def _git(pytester: pytest.Pytester, *args: str) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        ["git", "-C", str(pytester.path), *args],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    return result


def _init_repo(pytester: pytest.Pytester) -> None:
    if not (pytester.path / ".git").exists():
        _git(pytester, "init", "-q")


def _commit_all(pytester: pytest.Pytester, message: str = "initial") -> None:
    _init_repo(pytester)
    _git(pytester, "config", "user.email", "test@example.com")
    _git(pytester, "config", "user.name", "Test User")
    _git(pytester, "add", "-A")
    _git(pytester, "commit", "-q", "-m", message)


def _golden_path(
    pytester: pytest.Pytester, test_name: str, name: str | None = None
) -> Path:
    suffix = f"-{name}" if name else ""
    return pytester.path / test_name / f"{test_name}{suffix}.txt"


def _write_golden(
    pytester: pytest.Pytester,
    test_name: str,
    contents: str,
    *,
    name: str | None = None,
) -> Path:
    path = _golden_path(pytester, test_name, name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(contents, encoding="utf-8", newline="\n")
    return path


def _stage_path(pytester: pytest.Pytester, path: Path) -> None:
    _init_repo(pytester)
    relative = path.relative_to(pytester.path).as_posix()
    _git(pytester, "add", "--", relative)


def _stage_golden(
    pytester: pytest.Pytester,
    test_name: str,
    contents: str,
    *,
    name: str | None = None,
) -> Path:
    path = _write_golden(pytester, test_name, contents, name=name)
    _stage_path(pytester, path)
    return path


def _staged_contents(pytester: pytest.Pytester, path: Path) -> str:
    relative = path.relative_to(pytester.path).as_posix()
    return _git(pytester, "show", f":{relative}").stdout


# ---------------------------------------------------------------------------
# Basic behavior
# ---------------------------------------------------------------------------


def test_missing_golden_file_is_created_and_fails(pytester: pytest.Pytester) -> None:
    _init_repo(pytester)
    pytester.makepyfile(
        test_output="""
        def test_output(golden_file):
            with golden_file():
                print("hello")
        """
    )

    result = pytester.runpytest()
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*not tracked by git*"])

    golden = _golden_path(pytester, "test_output")
    assert golden.read_text() == "hello\n"

    # Staging the generated file accepts it.
    _stage_path(pytester, golden)
    pytester.runpytest().assert_outcomes(passed=1)


def test_matching_staged_golden_file_passes(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(
        test_output="""
        def test_output(golden_file):
            with golden_file():
                print("hello")
        """
    )
    _stage_golden(pytester, "test_output", "hello\n")

    pytester.runpytest().assert_outcomes(passed=1)


def test_mismatch_fails_updates_worktree_and_shows_diff(
    pytester: pytest.Pytester,
) -> None:
    pytester.makepyfile(
        test_output="""
        def test_output(golden_file):
            with golden_file():
                print("new")
        """
    )
    golden = _stage_golden(pytester, "test_output", "old\n")

    result = pytester.runpytest()
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(
        [
            "*didn't match its staged version*",
            "*STORED*",
            "*old*",
            "*COMPUTED*",
            "*new*",
            "*-old*",
            "*+new*",
        ]
    )

    # The generated output is written even though the test failed.
    assert golden.read_text() == "new\n"
    assert _staged_contents(pytester, golden) == "old\n"


def test_changed_output_can_be_staged_with_flag(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(
        test_output="""
        def test_output(golden_file):
            with golden_file():
                print("new")
        """
    )
    golden = _stage_golden(pytester, "test_output", "old\n")

    result = pytester.runpytest("--stage-golden")
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*staged the new version*"])
    assert golden.read_text() == "new\n"
    assert _staged_contents(pytester, golden) == "new\n"

    pytester.runpytest().assert_outcomes(passed=1)


def test_stage_golden_can_stage_a_new_file(pytester: pytest.Pytester) -> None:
    _init_repo(pytester)
    pytester.makepyfile(
        test_output="""
        def test_output(golden_file):
            with golden_file():
                print("hello")
        """
    )

    result = pytester.runpytest("--stage-golden")
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*generated and staged it*"])

    golden = _golden_path(pytester, "test_output")
    assert _staged_contents(pytester, golden) == "hello\n"
    pytester.runpytest().assert_outcomes(passed=1)


def test_dirty_golden_file_fails_even_when_output_matches(
    pytester: pytest.Pytester,
) -> None:
    pytester.makepyfile(
        test_output="""
        def test_output(golden_file):
            with golden_file():
                print("dirty")
        """
    )
    golden = _stage_golden(pytester, "test_output", "old\n")
    golden.write_text("dirty\n")

    result = pytester.runpytest()
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*didn't match its staged version*"])
    assert golden.read_text() == "dirty\n"


def test_staged_version_is_the_baseline(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(
        test_output="""
        def test_output(golden_file):
            with golden_file():
                print("new")
        """
    )
    golden = _write_golden(pytester, "test_output", "old\n")
    _commit_all(pytester)

    golden.write_text("new\n")
    _stage_path(pytester, golden)

    # The worktree and index match, even though HEAD still has the old version.
    pytester.runpytest().assert_outcomes(passed=1)


def test_golden_file_must_end_with_a_newline(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(
        test_output="""
        def test_output(golden_file):
            with golden_file():
                print("hello")
        """
    )
    golden = _stage_golden(pytester, "test_output", "hello")

    result = pytester.runpytest()
    result.assert_outcomes(failed=1)
    assert golden.read_text() == "hello\n"

    _stage_path(pytester, golden)
    pytester.runpytest().assert_outcomes(passed=1)


def test_gitignored_golden_file_fails_loudly(pytester: pytest.Pytester) -> None:
    _init_repo(pytester)
    (pytester.path / ".gitignore").write_text("test_output/\n")
    pytester.makepyfile(
        test_output="""
        def test_output(golden_file):
            with golden_file():
                print("hello")
        """
    )

    result = pytester.runpytest()
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*ignored by git*"])
    assert not _golden_path(pytester, "test_output").exists()


def test_git_filter_on_golden_files_fails_loudly(pytester: pytest.Pytester) -> None:
    _init_repo(pytester)
    (pytester.path / ".gitattributes").write_text("*.txt filter=lfs\n")
    pytester.makepyfile(
        test_output="""
        def test_output(golden_file):
            with golden_file():
                print("hello")
        """
    )

    result = pytester.runpytest()
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*do not support git filters*"])


def test_non_git_directory_fails_loudly(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Keep git from discovering a repository above the pytester temp directory.
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(pytester.path))
    pytester.makepyfile(
        test_output="""
        def test_output(golden_file):
            with golden_file():
                print("hello")
        """
    )

    result = pytester.runpytest()
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*require a git work tree*"])


def test_duplicate_golden_paths_fail_at_collection(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(
        test_duplicate="""
        import pytest

        class TestA:
            @pytest.mark.golden_file
            def test_same_name(self):
                print("a")

        class TestB:
            @pytest.mark.golden_file
            def test_same_name(self):
                print("b")
        """
    )

    result = pytester.runpytest()
    assert result.ret != 0
    output = result.stdout.str() + result.stderr.str()
    assert "Duplicate golden file" in output
    assert "TestA" in output
    assert "TestB" in output


# ---------------------------------------------------------------------------
# Diff rendering
# ---------------------------------------------------------------------------


def test_diff_levels_align_keyed_lines(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(
        test_output=r"""
        def test_output(golden_file):
            with golden_file(diff_levels=[r"[ \t]*([0-9A-Fa-f]+):"]):
                print("00000000: ADD RA, 0")
                print("00000001: ADD RA, RB")
                print("00000010: ADD RA, RL")
        """
    )
    _stage_golden(
        pytester,
        "test_output",
        "00000000: Add(dest=RA, src=0)\n"
        "00000001: Add(dest=RA, src=RB)\n"
        "00000010: Add(dest=RA, src=RL)\n",
    )

    result = pytester.runpytest()
    result.assert_outcomes(failed=1)

    output = result.stdout.str()
    expected_pairs = (
        "-00000000: Add(dest=RA, src=0)\n"
        "+00000000: ADD RA, 0\n"
        "-00000001: Add(dest=RA, src=RB)\n"
        "+00000001: ADD RA, RB\n"
        "-00000010: Add(dest=RA, src=RL)\n"
        "+00000010: ADD RA, RL"
    )
    assert expected_pairs in output


def test_diff_levels_align_hierarchical_headers(
    pytester: pytest.Pytester,
) -> None:
    pytester.makepyfile(
        test_output=r"""
        from pytest_shiny import golden_file

        @golden_file(diff_levels=[
            r"(HEADER [^\n]*)",
            r"[ \t]+(SUBHEADER [^\n]*)",
            r"[ \t]*([0-9A-Fa-f]+):",
        ])
        def test_output():
            print("HEADER A")
            print("  SUBHEADER X")
            print("    00000000: new-alpha")
            print("    00000001: new-beta")
            print("  SUBHEADER Y")
            print("    00000000: new-gamma")
            print("HEADER B")
            print("  SUBHEADER X")
            print("    00000000: new-delta")
        """
    )
    _stage_golden(
        pytester,
        "test_output",
        "HEADER A\n"
        "  SUBHEADER X\n"
        "    00000000: old-alpha\n"
        "    00000001: old-beta\n"
        "  SUBHEADER Y\n"
        "    00000000: old-gamma\n"
        "HEADER B\n"
        "  SUBHEADER X\n"
        "    00000000: old-delta\n",
    )

    result = pytester.runpytest()
    result.assert_outcomes(failed=1)

    output = result.stdout.str()
    expected_pairs = [
        "-    00000000: old-alpha\n+    00000000: new-alpha",
        "-    00000001: old-beta\n+    00000001: new-beta",
        "-    00000000: old-gamma\n+    00000000: new-gamma",
        "-    00000000: old-delta\n+    00000000: new-delta",
    ]
    positions = [output.index(pair) for pair in expected_pairs]
    assert positions == sorted(positions)


def test_diff_uses_ansi_colors_when_enabled(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(
        test_output="""
        def test_output(golden_file):
            with golden_file():
                print("new")
        """
    )
    _stage_golden(pytester, "test_output", "old\n")

    result = pytester.runpytest("--color=yes")
    result.assert_outcomes(failed=1)

    output = result.stdout.str()
    assert "\x1b[31m-old\x1b[0m" in output
    assert "\x1b[32m+new\x1b[0m" in output


# ---------------------------------------------------------------------------
# Names, decorators, and markers
# ---------------------------------------------------------------------------


def test_named_golden_file_uses_suffix(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(
        test_output="""
        def test_output(golden_file):
            with golden_file("part-two"):
                print("second part")
        """
    )
    _stage_golden(pytester, "test_output", "second part\n", name="part-two")

    pytester.runpytest().assert_outcomes(passed=1)


def test_stderr_is_captured(pytester: pytest.Pytester) -> None:
    _init_repo(pytester)
    pytester.makepyfile(
        test_output="""
        import sys

        def test_output(golden_file):
            with golden_file():
                print("out")
                print("err", file=sys.stderr)
        """
    )

    result = pytester.runpytest()
    result.assert_outcomes(failed=1)

    golden = _golden_path(pytester, "test_output")
    contents = golden.read_text()
    assert "STDOUT:" in contents
    assert "out" in contents
    assert "STDERR:" in contents
    assert "err" in contents
    assert contents.endswith("\n")


def test_marker_wraps_entire_test(pytester: pytest.Pytester) -> None:
    _init_repo(pytester)
    pytester.makepyfile(
        test_marked="""
        import pytest

        @pytest.mark.golden_file
        def test_marked():
            print("marked output")
        """
    )

    result = pytester.runpytest()
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*not tracked by git*"])

    golden = _golden_path(pytester, "test_marked")
    assert golden.read_text() == "marked output\n"

    _stage_path(pytester, golden)
    pytester.runpytest().assert_outcomes(passed=1)


def test_marker_accepts_name(pytester: pytest.Pytester) -> None:
    _init_repo(pytester)
    pytester.makepyfile(
        test_marked="""
        import pytest

        @pytest.mark.golden_file("part-two")
        def test_marked():
            print("second part")
        """
    )

    result = pytester.runpytest()
    result.assert_outcomes(failed=1)

    golden = _golden_path(pytester, "test_marked", name="part-two")
    assert golden.read_text() == "second part\n"

    _stage_path(pytester, golden)
    pytester.runpytest().assert_outcomes(passed=1)


def test_decorator_wraps_entire_test(pytester: pytest.Pytester) -> None:
    _init_repo(pytester)
    pytester.makepyfile(
        test_decorated="""
        from pytest_shiny import golden_file

        @golden_file
        def test_decorated():
            print("decorated output")
        """
    )

    result = pytester.runpytest()
    result.assert_outcomes(failed=1)

    golden = _golden_path(pytester, "test_decorated")
    assert golden.read_text() == "decorated output\n"

    _stage_path(pytester, golden)
    pytester.runpytest().assert_outcomes(passed=1)


def test_decorator_accepts_name(pytester: pytest.Pytester) -> None:
    _init_repo(pytester)
    pytester.makepyfile(
        test_decorated="""
        from pytest_shiny import golden_file

        @golden_file("part-two")
        def test_decorated():
            print("second part")
        """
    )

    result = pytester.runpytest()
    result.assert_outcomes(failed=1)

    golden = _golden_path(pytester, "test_decorated", name="part-two")
    assert golden.read_text() == "second part\n"

    _stage_path(pytester, golden)
    pytester.runpytest().assert_outcomes(passed=1)


# ---------------------------------------------------------------------------
# Other plugin behavior
# ---------------------------------------------------------------------------


def test_terminal_width_is_stable(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(
        test_width="""
        import os

        def test_width():
            assert os.environ["COLUMNS"] == "500"
        """
    )

    pytester.runpytest().assert_outcomes(passed=1)


def test_failure_output_is_written(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(
        test_fail="""
        def test_fail():
            print("some output")
            assert False, "boom"
        """
    )

    pytester.runpytest().assert_outcomes(failed=1)

    failure_file = (
        pytester.path / "tests" / "failure_outputs" / "test_fail" / "test_fail.md"
    )
    assert failure_file.is_file()
    contents = failure_file.read_text()
    assert "TRACEBACK" in contents
    assert "STDOUT" in contents
    assert "some output" in contents


def test_stale_failure_output_is_removed(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(
        test_pass="""
        def test_pass():
            pass
        """
    )
    failure_file = (
        pytester.path / "tests" / "failure_outputs" / "test_pass" / "test_pass.md"
    )
    failure_file.parent.mkdir(parents=True)
    failure_file.write_text("stale")

    pytester.runpytest().assert_outcomes(passed=1)

    assert not failure_file.exists()


def test_failure_output_can_be_disabled(pytester: pytest.Pytester) -> None:
    pytester.makeini(
        """
        [pytest]
        shiny_failure_output_dir =
        """
    )
    pytester.makepyfile(
        test_fail="""
        def test_fail():
            assert False
        """
    )

    pytester.runpytest().assert_outcomes(failed=1)

    assert not (pytester.path / "tests" / "failure_outputs").exists()
