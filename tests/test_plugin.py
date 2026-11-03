from __future__ import annotations

from pathlib import Path

import pytest


def _write_golden(pytester: pytest.Pytester, test_name: str, contents: str) -> Path:
    path = pytester.path / test_name / f"{test_name}.txt"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(contents)
    return path


def test_missing_golden_file_is_created_and_fails(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(
        test_output="""
        def test_output(golden_file):
            with golden_file():
                print("hello")
        """
    )

    result = pytester.runpytest()
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*Golden file didn't exist*"])

    golden = pytester.path / "test_output" / "test_output.txt"
    assert golden.read_text() == "hello"

    # The next run should pass now that the golden file exists.
    pytester.runpytest().assert_outcomes(passed=1)


def test_matching_golden_file_passes(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(
        test_output="""
        def test_output(golden_file):
            with golden_file():
                print("hello")
        """
    )
    _write_golden(pytester, "test_output", "hello")

    pytester.runpytest().assert_outcomes(passed=1)


def test_mismatch_fails_and_shows_diff(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(
        test_output="""
        def test_output(golden_file):
            with golden_file():
                print("new")
        """
    )
    _write_golden(pytester, "test_output", "old")

    result = pytester.runpytest()
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(
        [
            "*Golden file didn't match*",
            "*STORED*",
            "*old*",
            "*COMPUTED*",
            "*new*",
            "*-old*",
            "*+new*",
        ]
    )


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
    _write_golden(
        pytester,
        "test_output",
        "00000000: Add(dest=RA, src=0)\n"
        "00000001: Add(dest=RA, src=RB)\n"
        "00000010: Add(dest=RA, src=RL)",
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
    _write_golden(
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
        "    00000000: old-delta",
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
    _write_golden(pytester, "test_output", "old")

    result = pytester.runpytest("--color=yes")
    result.assert_outcomes(failed=1)

    output = result.stdout.str()
    assert "\x1b[31m-old\x1b[0m" in output
    assert "\x1b[32m+new\x1b[0m" in output


def test_regen_golden_updates_golden_file(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(
        test_output="""
        def test_output(golden_file):
            with golden_file():
                print("new")
        """
    )
    golden = _write_golden(pytester, "test_output", "old")

    result = pytester.runpytest("--regen-golden")
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*Updated golden file*"])
    assert golden.read_text() == "new"

    pytester.runpytest().assert_outcomes(passed=1)


def test_named_golden_file_uses_suffix(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(
        test_output="""
        def test_output(golden_file):
            with golden_file("part-two"):
                print("second part")
        """
    )
    golden = pytester.path / "test_output" / "test_output-part-two.txt"
    golden.parent.mkdir(parents=True, exist_ok=True)
    golden.write_text("second part")

    pytester.runpytest().assert_outcomes(passed=1)


def test_stderr_is_captured(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(
        test_output="""
        import sys

        def test_output(golden_file):
            with golden_file():
                print("out")
                print("err", file=sys.stderr)
        """
    )

    pytester.runpytest().assert_outcomes(failed=1)

    golden = pytester.path / "test_output" / "test_output.txt"
    contents = golden.read_text()
    assert "STDOUT:" in contents
    assert "out" in contents
    assert "STDERR:" in contents
    assert "err" in contents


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


def test_marker_wraps_entire_test(pytester: pytest.Pytester) -> None:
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
    result.stdout.fnmatch_lines(["*Golden file didn't exist*"])

    golden = pytester.path / "test_marked" / "test_marked.txt"
    assert golden.read_text() == "marked output"

    pytester.runpytest().assert_outcomes(passed=1)


def test_marker_accepts_name(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(
        test_marked="""
        import pytest

        @pytest.mark.golden_file("part-two")
        def test_marked():
            print("second part")
        """
    )

    pytester.runpytest().assert_outcomes(failed=1)

    golden = pytester.path / "test_marked" / "test_marked-part-two.txt"
    assert golden.read_text() == "second part"

    pytester.runpytest().assert_outcomes(passed=1)


def test_decorator_wraps_entire_test(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(
        test_decorated="""
        from pytest_shiny import golden_file

        @golden_file
        def test_decorated():
            print("decorated output")
        """
    )

    pytester.runpytest().assert_outcomes(failed=1)

    golden = pytester.path / "test_decorated" / "test_decorated.txt"
    assert golden.read_text() == "decorated output"

    pytester.runpytest().assert_outcomes(passed=1)


def test_decorator_accepts_name(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(
        test_decorated="""
        from pytest_shiny import golden_file

        @golden_file("part-two")
        def test_decorated():
            print("second part")
        """
    )

    pytester.runpytest().assert_outcomes(failed=1)

    golden = pytester.path / "test_decorated" / "test_decorated-part-two.txt"
    assert golden.read_text() == "second part"

    pytester.runpytest().assert_outcomes(passed=1)
