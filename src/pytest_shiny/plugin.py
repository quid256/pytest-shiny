"""pytest plugin implementing stdout/stderr golden-file regression tests.

Typical usage::

    def test_something(regression):
        with regression():
            print("this output is compared against the golden file")

The golden file lives next to the test module, in a directory named after the
module (the same convention used by ``pytest-datadir``)::

    tests/test_something.py
    tests/test_something/test_something.txt

Pass ``--regen`` to rewrite golden files for regression tests that fail.
"""

from __future__ import annotations

import contextlib
import difflib
import os
from contextlib import contextmanager
from io import StringIO
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from strip_ansi import strip_ansi

if TYPE_CHECKING:
    from collections.abc import Iterator

_DEFAULT_TERMINAL_WIDTH = "500"
_DEFAULT_FAILURE_OUTPUT_DIR = "tests/failure_outputs"


class RegressionError(Exception):
    """Raised when a regression golden file is missing or does not match."""


def regression_test(func=None, *, name: str | None = None):
    """Decorator form of ``@pytest.mark.regression``.

    Can be used as ``@regression_test``, ``@regression_test()``,
    ``@regression_test("part-two")``, or ``@regression_test(name="part-two")``.
    """
    if callable(func):
        return pytest.mark.regression(name=name)(func)

    if func is not None:
        name = func

    def decorate(f):
        return pytest.mark.regression(name=name)(f)

    return decorate


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        "regression(name=None): capture stdout/stderr for the whole test and "
        "compare it with a golden file",
    )


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("regressions")
    group.addoption(
        "--regen",
        action="store_true",
        default=False,
        help="Regenerate all failed regression test files in this run",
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


@pytest.fixture
def regression(
    request: pytest.FixtureRequest,
    lazy_datadir: Any,
    original_datadir: Path,
):
    """Capture stdout/stderr and compare it with a golden file.

    The fixture returns a context manager.  The golden file name is the test
    name, optionally suffixed with ``-<name>`` when the context manager is
    called with a name::

        with regression():
            ...

        with regression("part-two"):
            ...

    The first form uses ``<test_name>.txt``; the second uses
    ``<test_name>-part-two.txt``.
    """
    regen = request.config.getoption("--regen")

    @contextmanager
    def mgr(name: str | None = None) -> Iterator[None]:
        golden_name = request.node.name + (f"-{name}" if name else "")
        to_file_path = original_datadir / f"{golden_name}.txt"
        from_file_path = lazy_datadir / f"{golden_name}.txt"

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
            print(">>>> FAILED WHILE ATTEMPTING TO GET STDOUT FOR REGRESSION TEST")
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

        out = out_buffer.getvalue().strip()
        err = err_buffer.getvalue().strip()
        if not err:
            combined_output = out
        else:
            combined_output = f"STDOUT:\n{out}\n\nSTDERR:\n{err}"

        def _print_diff(stored: str, computed: str) -> None:
            print("*" * 20 + " STORED " + "*" * 20)
            print(stored)
            print("*" * 20 + " COMPUTED " + "*" * 20)
            print(computed)
            print("*" * 20 + " DIFF " + "*" * 20)
            diff_string = "\n".join(
                difflib.unified_diff(
                    stored.splitlines(),
                    computed.splitlines(),
                    fromfile="STORED",
                    tofile="COMPUTED",
                    n=100,
                    lineterm="",
                )
            )
            print(diff_string)

        if not from_file_path.is_file():
            _print_diff("", combined_output)

            to_file_path.parent.mkdir(exist_ok=True, parents=True)
            to_file_path.write_text(combined_output)
            raise RegressionError(
                "Regression test file didn't exist, just generated it"
            )

        cur_val = from_file_path.read_text().strip()
        if cur_val != combined_output:
            _print_diff(cur_val, combined_output)

            if regen:
                to_file_path.write_text(combined_output)
                raise RegressionError("Updated regression test file")
            else:
                raise RegressionError("Regression file didn't match")

    return mgr


def _regression_marker_name(marker: Any) -> str | None:
    if marker is None:
        return None
    if marker.args:
        return marker.args[0]
    return marker.kwargs.get("name")


def pytest_runtest_setup(item: pytest.Item) -> None:
    """Make sure the regression fixture is available for marked tests."""
    if item.get_closest_marker("regression") is None:
        return
    if not hasattr(item, "fixturenames"):
        return
    if "regression" not in item.fixturenames:
        item.fixturenames.append("regression")


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_call(item: pytest.Item):
    """Wrap the entire test body when it is marked with ``regression``."""
    marker = item.get_closest_marker("regression")
    if marker is None:
        yield
        return

    regression = item.funcargs["regression"]
    with regression(_regression_marker_name(marker)):
        yield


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
