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


def _assert_golden_failure(
    result: pytest.RunResult, count: int = 1, noun: str = "golden mismatch"
) -> None:
    assert result.ret != 0
    if count != 1 and noun == "golden mismatch":
        noun = "golden mismatches"
    result.stdout.fnmatch_lines([f"*{count} {noun}*"])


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
    _assert_golden_failure(result)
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
    _assert_golden_failure(result)
    result.stdout.fnmatch_lines(
        [
            "*didn't match its staged version*",
            "--- STORED",
            "+++ COMPUTED",
            "-old",
            "+new",
        ]
    )
    output = result.stdout.str()
    assert "******************** STORED ********************" not in output
    assert "******************** COMPUTED ********************" not in output

    # The generated output is written even though the test failed.
    assert golden.read_text() == "new\n"
    assert _staged_contents(pytester, golden) == "old\n"


def test_full_stored_and_computed_output_can_be_enabled(
    pytester: pytest.Pytester,
) -> None:
    pytester.makepyfile(
        test_output="""
        def test_output(golden_file):
            with golden_file():
                print("new")
        """
    )
    _stage_golden(pytester, "test_output", "old\n")

    result = pytester.runpytest("--golden-show-stored-computed")
    _assert_golden_failure(result)
    result.stdout.fnmatch_lines(
        [
            "******************** STORED ********************",
            "old",
            "******************** COMPUTED ********************",
            "new",
            "******************** DIFF ********************",
            "-old",
            "+new",
        ]
    )


def test_full_stored_and_computed_output_can_be_enabled_in_ini(
    pytester: pytest.Pytester,
) -> None:
    pytester.makeini(
        """
        [pytest]
        shiny_golden_show_stored_computed = true
        """
    )
    pytester.makepyfile(
        test_output="""
        def test_output(golden_file):
            with golden_file():
                print("new")
        """
    )
    _stage_golden(pytester, "test_output", "old\n")

    result = pytester.runpytest()
    _assert_golden_failure(result)
    output = result.stdout.str()
    assert "******************** STORED ********************" in output
    assert "******************** COMPUTED ********************" in output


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
    _assert_golden_failure(result)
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
    _assert_golden_failure(result)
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
    _assert_golden_failure(result)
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
    _assert_golden_failure(result)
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
    _assert_golden_failure(result)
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
    _assert_golden_failure(result)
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
    _assert_golden_failure(result)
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
    _assert_golden_failure(result)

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
    _assert_golden_failure(result)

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
    _assert_golden_failure(result)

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
    _assert_golden_failure(result)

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
    _assert_golden_failure(result)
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
    _assert_golden_failure(result)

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
    _assert_golden_failure(result)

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
    _assert_golden_failure(result)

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


def test_failure_output_for_removed_test_is_removed(
    pytester: pytest.Pytester,
) -> None:
    pytester.makepyfile(
        test_removed="""
        def test_removed():
            assert False

        def test_kept():
            pass
        """
    )
    failure_file = (
        pytester.path
        / "tests"
        / "failure_outputs"
        / "test_removed"
        / "test_removed.md"
    )

    pytester.runpytest().assert_outcomes(failed=1, passed=1)
    assert failure_file.is_file()

    pytester.makepyfile(
        test_removed="""
        def test_kept():
            pass
        """
    )
    pytester.runpytest().assert_outcomes(passed=1)

    assert not failure_file.exists()


def test_failure_output_for_deleted_module_is_removed(
    pytester: pytest.Pytester,
) -> None:
    pytester.makepyfile(
        test_gone="""
        def test_gone():
            assert False
        """
    )
    failure_file = (
        pytester.path / "tests" / "failure_outputs" / "test_gone" / "test_gone.md"
    )

    pytester.runpytest().assert_outcomes(failed=1)
    assert failure_file.is_file()

    (pytester.path / "test_gone.py").unlink()
    pytester.makepyfile(
        test_other="""
        def test_other():
            pass
        """
    )
    pytester.runpytest().assert_outcomes(passed=1)

    assert not failure_file.exists()


def test_failure_output_for_deselected_test_is_kept(
    pytester: pytest.Pytester,
) -> None:
    pytester.makepyfile(
        test_outputs="""
        def test_fail():
            assert False

        def test_pass():
            pass
        """
    )
    failure_file = (
        pytester.path
        / "tests"
        / "failure_outputs"
        / "test_outputs"
        / "test_fail.md"
    )

    pytester.runpytest().assert_outcomes(failed=1, passed=1)
    assert failure_file.is_file()

    pytester.runpytest("-k", "test_pass").assert_outcomes(passed=1, deselected=1)

    assert failure_file.is_file()


def test_failure_outputs_are_kept_on_collection_error(
    pytester: pytest.Pytester,
) -> None:
    pytester.makepyfile(
        test_fail="""
        def test_fail():
            assert False
        """
    )
    failure_file = (
        pytester.path / "tests" / "failure_outputs" / "test_fail" / "test_fail.md"
    )

    pytester.runpytest().assert_outcomes(failed=1)
    assert failure_file.is_file()

    pytester.makepyfile("test_broken=def test_broken(:\n")
    result = pytester.runpytest()
    assert result.ret != 0

    assert failure_file.is_file()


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


# ---------------------------------------------------------------------------
# Golden failure status
# ---------------------------------------------------------------------------


def test_golden_failure_has_distinct_status_and_summary(
    pytester: pytest.Pytester,
) -> None:
    pytester.makepyfile(
        test_golden="""
        def test_golden(golden_file):
            with golden_file():
                print("new")

        def test_real_failure():
            assert 1 == 2
        """
    )
    _stage_golden(pytester, "test_golden", "old\n")

    result = pytester.runpytest()
    assert result.ret != 0
    result.stdout.fnmatch_lines(
        [
            "*golden mismatch*",
            "*GOLDEN test_golden.py::test_golden*",
            "*FAILED test_golden.py::test_real_failure*",
            "*1 failed, 1 golden mismatch*",
        ]
    )
    # Golden failures show a concise message and diff, not the traceback.
    output = result.stdout.str()
    assert "Golden file didn't match its staged version" in output
    assert "--- STORED" in output
    assert "-old" in output
    assert "+new" in output
    assert "GoldenFileError" not in output
    assert "golden_file = <function" not in output


def test_multiple_golden_failures_are_pluralized(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(
        test_golden="""
        def test_one(golden_file):
            with golden_file(path="one.txt"):
                print("new one")

        def test_two(golden_file):
            with golden_file(path="two.txt"):
                print("new two")
        """
    )
    datadir = pytester.path / "test_golden"
    datadir.mkdir()
    for stem in ("one", "two"):
        path = datadir / f"{stem}.txt"
        path.write_text("old\n")
        _stage_path(pytester, path)

    result = pytester.runpytest()
    _assert_golden_failure(result, count=2)
    result.stdout.fnmatch_lines(["*2 golden mismatches*"])


def test_golden_status_is_configurable(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(
        test_golden="""
        def test_golden(golden_file):
            with golden_file():
                print("new")
        """
    )
    _stage_golden(pytester, "test_golden", "old\n")

    result = pytester.runpytest(
        "--golden-status-letter=M",
        "--golden-status-category=needs restage",
        "--golden-status-word=RESTAGE",
    )
    _assert_golden_failure(result, noun="needs restage")
    result.stdout.fnmatch_lines(
        [
            "*test_golden.py M*",
            "*needs restage*",
            "*RESTAGE test_golden.py::test_golden*",
        ]
    )


def test_golden_status_can_be_configured_in_ini(pytester: pytest.Pytester) -> None:
    pytester.makeini(
        """
        [pytest]
        shiny_golden_status_letter = M
        shiny_golden_status_category = needs review
        shiny_golden_status_word = REVIEW
        """
    )
    pytester.makepyfile(
        test_golden="""
        def test_golden(golden_file):
            with golden_file():
                print("new")
        """
    )
    _stage_golden(pytester, "test_golden", "old\n")

    result = pytester.runpytest()
    _assert_golden_failure(result, noun="needs review")
    result.stdout.fnmatch_lines(
        [
            "*test_golden.py M*",
            "*needs review*",
            "*REVIEW test_golden.py::test_golden*",
        ]
    )


def test_golden_status_can_be_disabled(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(
        test_golden="""
        def test_golden(golden_file):
            with golden_file():
                print("new")
        """
    )
    _stage_golden(pytester, "test_golden", "old\n")

    result = pytester.runpytest("--no-golden-status")
    result.assert_outcomes(failed=1)
    output = result.stdout.str()
    assert "GOLDEN test_golden.py" not in output
    assert "golden mismatch in" not in output


def test_golden_failure_metadata_is_available_to_plugins(
    pytester: pytest.Pytester,
) -> None:
    pytester.makeconftest(
        """
        from pathlib import Path

        from pytest_shiny import is_golden_failure

        def pytest_runtest_logreport(report):
            if report.when == "call" and is_golden_failure(report):
                metadata = dict(report.user_properties)
                Path("golden-metadata.txt").write_text(repr(metadata))
        """
    )
    pytester.makepyfile(
        test_golden="""
        def test_golden(golden_file):
            with golden_file():
                print("new")
        """
    )
    golden = _stage_golden(pytester, "test_golden", "old\n")

    result = pytester.runpytest()
    _assert_golden_failure(result)

    metadata = (pytester.path / "golden-metadata.txt").read_text()
    assert "'pytest-shiny.golden-failure': True" in metadata
    assert "'pytest-shiny.golden-file':" in metadata
    assert str(golden) in metadata


# ---------------------------------------------------------------------------
# Explicit golden paths
# ---------------------------------------------------------------------------


def test_fixture_accepts_nested_relative_path(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(
        test_output="""
        def test_output(golden_file):
            with golden_file(path="abs_i8/ir1.txt"):
                print("hello")
        """
    )
    golden = pytester.path / "test_output" / "abs_i8" / "ir1.txt"
    golden.parent.mkdir(parents=True)
    golden.write_text("hello\n")
    _stage_path(pytester, golden)

    pytester.runpytest().assert_outcomes(passed=1)
    assert not (pytester.path / "test_output" / "test_output.txt").exists()


def test_marker_accepts_path(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(
        test_marked="""
        import pytest

        @pytest.mark.golden_file(path="group/case.txt")
        def test_marked():
            print("hello")
        """
    )
    golden = pytester.path / "test_marked" / "group" / "case.txt"
    golden.parent.mkdir(parents=True)
    golden.write_text("hello\n")
    _stage_path(pytester, golden)

    pytester.runpytest().assert_outcomes(passed=1)


def test_decorator_accepts_path(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(
        test_decorated="""
        from pytest_shiny import golden_file

        @golden_file(path="group/case.txt")
        def test_decorated():
            print("hello")
        """
    )
    golden = pytester.path / "test_decorated" / "group" / "case.txt"
    golden.parent.mkdir(parents=True)
    golden.write_text("hello\n")
    _stage_path(pytester, golden)

    pytester.runpytest().assert_outcomes(passed=1)


# ---------------------------------------------------------------------------
# Compare-only mode
# ---------------------------------------------------------------------------


def test_golden_no_write_leaves_mismatched_worktree_unchanged(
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

    result = pytester.runpytest("--golden-no-write")
    _assert_golden_failure(result)
    result.stdout.fnmatch_lines(["*worktree file was left unchanged*"])
    assert golden.read_text() == "old\n"
    assert _staged_contents(pytester, golden) == "old\n"


def test_golden_no_write_does_not_create_missing_file(
    pytester: pytest.Pytester,
) -> None:
    _init_repo(pytester)
    pytester.makepyfile(
        test_output="""
        def test_output(golden_file):
            with golden_file():
                print("hello")
        """
    )

    result = pytester.runpytest("--golden-no-write")
    _assert_golden_failure(result)
    result.stdout.fnmatch_lines(["*it was not generated*"])
    assert not _golden_path(pytester, "test_output").exists()


def test_golden_no_write_does_not_sync_a_matching_dirty_file(
    pytester: pytest.Pytester,
) -> None:
    pytester.makepyfile(
        test_output="""
        def test_output(golden_file):
            with golden_file():
                print("hello")
        """
    )
    golden = _stage_golden(pytester, "test_output", "hello\n")
    golden.write_text("dirty\n")

    pytester.runpytest("--golden-no-write").assert_outcomes(passed=1)
    assert golden.read_text() == "dirty\n"


def test_golden_no_write_conflicts_with_stage_golden(
    pytester: pytest.Pytester,
) -> None:
    result = pytester.runpytest("--golden-no-write", "--stage-golden")
    assert result.ret != 0
    output = result.stdout.str() + result.stderr.str()
    assert "cannot be combined" in output


def test_invalid_golden_status_color_fails_early(pytester: pytest.Pytester) -> None:
    result = pytester.runpytest("--golden-status-color=chartreuse")
    assert result.ret != 0
    output = result.stdout.str() + result.stderr.str()
    assert "Unknown golden status color" in output


def test_golden_no_write_can_be_enabled_in_ini(pytester: pytest.Pytester) -> None:
    pytester.makeini(
        """
        [pytest]
        shiny_golden_no_write = true
        """
    )
    pytester.makepyfile(
        test_output="""
        def test_output(golden_file):
            with golden_file():
                print("new")
        """
    )
    golden = _stage_golden(pytester, "test_output", "old\n")

    result = pytester.runpytest()
    _assert_golden_failure(result)
    assert golden.read_text() == "old\n"


def test_golden_failure_output_file_is_concise(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(
        test_output="""
        def test_output(golden_file):
            with golden_file():
                print("new")
        """
    )
    _stage_golden(pytester, "test_output", "old\n")

    result = pytester.runpytest()
    _assert_golden_failure(result)

    failure_file = (
        pytester.path
        / "tests"
        / "failure_outputs"
        / "test_output"
        / "test_output.md"
    )
    contents = failure_file.read_text()
    assert "GOLDEN FILE" in contents
    assert "Golden file didn't match its staged version" in contents
    assert "--- STORED" in contents
    assert "GoldenFileError" not in contents
    assert "TRACEBACK" not in contents


def test_golden_diff_colors_survive_report_serialization(
    pytester: pytest.Pytester,
) -> None:
    # Simulate what pytest-xdist does: the controller receives a plain string
    # longrepr instead of the report object created on the worker.
    pytester.makeconftest(
        """
        import pytest

        @pytest.hookimpl(tryfirst=True)
        def pytest_runtest_logreport(report):
            if report.when == "call" and report.failed:
                report.longrepr = str(report.longrepr)
        """
    )
    pytester.makepyfile(
        test_output="""
        def test_output(golden_file):
            with golden_file():
                print("new")
        """
    )
    _stage_golden(pytester, "test_output", "old\n")

    result = pytester.runpytest("--color=yes")
    _assert_golden_failure(result)

    output = result.stdout.str()
    assert "\x1b[31m-old\x1b[0m" in output
    assert "\x1b[32m+new\x1b[0m" in output
