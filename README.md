# pytest-shiny

Golden-file regression testing for pytest, driven by captured stdout/stderr.

Write a test that prints whatever you want to lock down, wrap it in the
`regression` fixture, and the plugin compares the captured output against a
text file next to your test module. If the file does not exist yet, it is
created and the test fails once so you can review it.

```python
def test_report(regression):
    with regression():
        print("some output")
        print("more output")
```

The golden file is stored using the same directory convention as
[`pytest-datadir`](https://pypi.org/project/pytest-datadir/):

```text
tests/test_report.py
tests/test_report/test_report.txt
```

## Installation

From a git repository:

```bash
uv add --dev "pytest-shiny @ git+https://github.com/you/pytest-shiny"
```

For a local checkout:

```bash
uv add --dev "pytest-shiny @ git+file:///home/chris/dev/pytest-shiny"
```

The package registers itself as a pytest plugin through the `pytest11` entry
point, so no `conftest.py` changes are required.

## Usage

### Basic comparison

```python
def test_constructor(regression):
    with regression():
        print(repr(MyThing(1, 2)))
```

The first run creates `tests/test_constructor/test_constructor.txt` and fails
with `RegressionError`. Review the file, commit it, and subsequent runs compare
against it.

### Multiple golden files per test

Pass a name to the context manager:

```python
def test_report(regression):
    with regression("summary"):
        print_summary()

    with regression("details"):
        print_details()
```

This uses `test_report-summary.txt` and `test_report-details.txt`.

### Updating golden files

Run pytest with `--regen` to rewrite golden files for regression tests that
fail:

```bash
pytest --regen
```

The test still fails for that run (so you notice the change), but the file is
updated. Run pytest again to confirm it passes.

### stdout and stderr

Both streams are captured. If stderr is non-empty, the golden file contains:

```text
STDOUT:
...

STDERR:
...
```

If stderr is empty, only the stdout text is stored.

### Stable terminal width

The plugin sets `COLUMNS=500` for the duration of the test session (and again
inside each `regression()` block) so output that depends on terminal width is
stable across machines.

## Failure output files

When a test fails during the call phase, the plugin writes a Markdown file with
the traceback and captured output:

```text
tests/failure_outputs/<test path>.md
```

These files are removed automatically when the test passes again, and empty
directories are cleaned up at the end of the session.

The location can be changed with the `shiny_failure_output_dir` ini option:

```toml
[tool.pytest.ini_options]
shiny_failure_output_dir = "test-artifacts/failures"
```

Set it to an empty string to disable failure output files entirely:

```toml
[tool.pytest.ini_options]
shiny_failure_output_dir = ""
```

## Notes on naming

`pytest-shiny` follows the usual `pytest-*` naming convention for pytest
plugins. The import package is `pytest_shiny`.
