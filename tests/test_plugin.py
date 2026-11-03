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
        def test_output(regression):
            with regression():
                print("hello")
        """
    )

    result = pytester.runpytest()
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*Regression test file didn't exist*"])

    golden = pytester.path / "test_output" / "test_output.txt"
    assert golden.read_text() == "hello"

    # The next run should pass now that the golden file exists.
    pytester.runpytest().assert_outcomes(passed=1)


def test_matching_golden_file_passes(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(
        test_output="""
        def test_output(regression):
            with regression():
                print("hello")
        """
    )
    _write_golden(pytester, "test_output", "hello")

    pytester.runpytest().assert_outcomes(passed=1)


def test_mismatch_fails_and_shows_diff(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(
        test_output="""
        def test_output(regression):
            with regression():
                print("new")
        """
    )
    _write_golden(pytester, "test_output", "old")

    result = pytester.runpytest()
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(
        [
            "*Regression file didn't match*",
            "*STORED*",
            "*old*",
            "*COMPUTED*",
            "*new*",
            "*-old*",
            "*+new*",
        ]
    )


def test_regen_updates_golden_file(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(
        test_output="""
        def test_output(regression):
            with regression():
                print("new")
        """
    )
    golden = _write_golden(pytester, "test_output", "old")

    result = pytester.runpytest("--regen")
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*Updated regression test file*"])
    assert golden.read_text() == "new"

    pytester.runpytest().assert_outcomes(passed=1)


def test_named_regression_uses_suffix(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(
        test_output="""
        def test_output(regression):
            with regression("part-two"):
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

        def test_output(regression):
            with regression():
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

        @pytest.mark.regression
        def test_marked():
            print("marked output")
        """
    )

    result = pytester.runpytest()
    result.assert_outcomes(failed=1)
    result.stdout.fnmatch_lines(["*Regression test file didn't exist*"])

    golden = pytester.path / "test_marked" / "test_marked.txt"
    assert golden.read_text() == "marked output"

    pytester.runpytest().assert_outcomes(passed=1)


def test_marker_accepts_name(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(
        test_marked="""
        import pytest

        @pytest.mark.regression("part-two")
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
        from pytest_shiny import regression_test

        @regression_test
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
        from pytest_shiny import regression_test

        @regression_test("part-two")
        def test_decorated():
            print("second part")
        """
    )

    pytester.runpytest().assert_outcomes(failed=1)

    golden = pytester.path / "test_decorated" / "test_decorated-part-two.txt"
    assert golden.read_text() == "second part"

    pytester.runpytest().assert_outcomes(passed=1)
