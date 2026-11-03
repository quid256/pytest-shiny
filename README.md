# pytest-shiny

> [!CAUTION]
> This code was pulled out of a larger project via LLM w/ very little supervision. Use at
> your own risk.

Golden-file testing for pytest, driven by captured stdout/stderr.

Write a test that prints whatever you want to lock down, wrap it in the
`golden_file` fixture, and the plugin compares the captured output against a
text file next to your test module. If the file does not exist yet, it is
created and the test fails once so you can review it.

```python
def test_report(golden_file):
    with golden_file():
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

```bash
uv add --dev "git+https://github.com/quid256/pytest-shiny"
```

The package registers itself as a pytest plugin through the `pytest11` entry
point, so no `conftest.py` changes are required.

## Usage

### Basic comparison

```python
def test_constructor(golden_file):
    with golden_file():
        print(repr(MyThing(1, 2)))
```

The first run creates `tests/test_constructor/test_constructor.txt` and fails
with `GoldenFileError`. Review the file, commit it, and subsequent runs compare
against it.

### Multiple golden files per test

Pass a name to the context manager:

```python
def test_report(golden_file):
    with golden_file("summary"):
        print_summary()

    with golden_file("details"):
        print_details()
```

This uses `test_report-summary.txt` and `test_report-details.txt`.

### Custom diff alignment

By default, golden files are compared with a normal line-based diff. If your
output is structured, pass `diff_levels` to align related lines before diffing:

```python
def test_disassembly(golden_file):
    with golden_file(diff_levels=[r"[ \t]*([0-9A-Fa-f]+):"]):
        print_disassembly()
```

Each entry in `diff_levels` is a regex that defines one alignment level:

- It is matched at the start of a line. You do not need to write `^`.
- It must contain exactly one capture group. The captured text is used as the
  alignment key.
- A match starts a chunk that runs until the next match. Chunks are always whole
  lines.
- The next level is applied recursively inside paired chunks.
- When no levels remain, the chunk bodies are compared with a normal line diff.

For example, the config above groups output by address, so lines with the same
address are shown next to each other in the diff.

Levels can be nested to align hierarchical output:

```python
@golden_file(diff_levels=[
    r"(HEADER [^\n]*)",
    r"[ \t]+(SUBHEADER [^\n]*)",
    r"[ \t]*([0-9A-Fa-f]+):",
])
def test_report():
    print_report()
```

This aligns headers first, then subheaders within each header, then address-keyed
records within each subheader, then finally line-diffs the record bodies. The
same `diff_levels` argument is available on the context manager, decorator, and
`@pytest.mark.golden_file` marker.

Regexes are compiled with `re.MULTILINE`, so `^` and `$` refer to line
boundaries. Use `[ \t]*` rather than `\s*` for indentation, since `\s` also
matches newlines. Inline flags such as `(?i)` are supported.

The rendered diff is colored using pytest's normal color settings: removed lines
are red, added lines are green, and hunk headers are cyan. Pass `--color=no` or
set `NO_COLOR` to disable colors. Failure output files are written without ANSI
codes.

### Wrapping the whole test body

If you want to capture everything a test prints, use the `golden_file` marker
instead of a `with` block:

```python
import pytest

@pytest.mark.golden_file
def test_report():
    print_summary()
    print_details()
```

The marker also accepts a name:

```python
@pytest.mark.golden_file("summary")
def test_report():
    print_summary()
```

There is a decorator equivalent if you prefer importing it directly:

```python
from pytest_shiny import golden_file

@golden_file
def test_report():
    print_summary()

@golden_file("summary")
def test_report_named():
    print_summary()
```

`@golden_file` can also be used as `@golden_file()` or
`@golden_file(name="summary")`.

Do not combine the marker/decorator with an explicit `with golden_file():` block
in the same test; the marker already wraps the entire test body.

### Updating golden files

Run pytest with `--regen-golden` to rewrite golden files for tests that fail:

```bash
pytest --regen-golden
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

The plugin sets the environment var `COLUMNS=500` for the duration of the test session
(and again inside each `golden_file()` block) so output that depends on terminal width is
stable across machines.

## Failure output files

When a test fails during the call phase, the plugin writes a Markdown file with
the traceback and captured output:

```text
tests/failure_outputs/<test path>.md
```

These files are removed automatically when the test passes again, and empty
directories are cleaned up at the end of the session.

The location can be changed with the `shiny_failure_output_dir` ini option.
It is a normal pytest ini option, so it can be set in `pyproject.toml`:

```toml
[tool.pytest.ini_options]
shiny_failure_output_dir = "test-artifacts/failures"
```

Set it to an empty string to disable failure output files entirely:

```toml
[tool.pytest.ini_options]
shiny_failure_output_dir = ""
```

It can also be set in `pytest.ini`, `tox.ini`, or `setup.cfg` using the usual
pytest configuration syntax.
