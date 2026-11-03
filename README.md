# pytest-shiny

> [!CAUTION]
> This code was pulled out of a larger project via LLM w/ very little supervision. Use at
> your own risk.

Golden-file testing for pytest, driven by captured stdout/stderr.

Write a test that prints whatever you want to lock down, wrap it in the
`golden_file` fixture, and the plugin captures the output into a text file next
to your test module. The test passes when the file matches the version staged in
git. If no errors are raised, a test run writes the captured output to the worktree

the test fails while that output differs from the staged version, so you can either
- review the diff, modify the code, stage it when the diff looks right
- modify the code until the diff goes away
after which, the test will pass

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

The first run creates `tests/test_constructor/test_constructor.txt` (using the same
directory convention as [`pytest-datadir`](https://pypi.org/project/pytest-datadir/)) and
fails because the file is not tracked by git yet. Review the file, stage it (or rerun with
`--stage-golden`), and subsequent runs compare the generated output against the staged
version.

Golden files are ordinary text files. They must be tracked by git, use UTF-8,
and end with a newline. Linked git worktrees are supported.

The plugin does not modify any git configuration; if it finds a bare repository,
git-lfs, a git filter, a working-tree encoding, an unresolved merge conflict,
or a gitignored golden file, it fails loudly.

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

A successful test run always writes the captured output to the golden file. The
test fails if that differs from the staged version. Accept the change by staging
the file:

```bash
git add tests/test_report/test_report.txt
```

Or let pytest stage golden files that it generated or updated during the run:

```bash
pytest --stage-golden
```

The test still fails for that run (so you notice the change), but the file is
written and staged. Run pytest again to confirm it passes.

`--regen-golden` is kept as a deprecated alias for `--stage-golden`.

### stdout and stderr

Both streams are captured. If stderr is non-empty, the golden file contains:

```text
STDOUT:
...

STDERR:
...
```

If stderr is empty, only the stdout text is stored. Output is normalized to LF
line endings with one trailing newline for non-empty text.

### Duplicate golden files

The plugin reserves golden file paths for marker/decorator tests at collection
time, and checks for collisions again at runtime for explicit `with` blocks. It
fails if two tests use the same path. This can happen, for example, when two test
classes in the same module define methods with the same name.

### Stable terminal width

The plugin sets the environment var `COLUMNS=500` for the duration of the test session
(and again inside each `golden_file()` block) so output that depends on terminal width is
stable across machines.

## Failure output files

When a test fails during the call phase (i.e., raises an exception),
the plugin writes a Markdown file with the traceback and captured output:

```text
tests/failure_outputs/<test path>.md
```

These files are removed automatically when the test stops failing, and empty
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
