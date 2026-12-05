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

Use `path=` when the derived name is not the layout you want. Relative paths
are resolved against the test module's datadir:

```python
def test_compiler_pipeline(program, stage, golden_file):
    with golden_file(path=f"{program.name}/{stage.name}.txt"):
        compile_and_print(program, stage)
```

This writes `tests/test_compiler_pipeline/<program>/<stage>.txt` instead of a
flat `test_compiler_pipeline[<params>].txt` file. Absolute paths are also
accepted, but must still be inside the git work tree. `name=` and `path=` are
mutually exclusive. The same `path=` argument is available on the marker and
decorator:

```python
@pytest.mark.golden_file(path="group/case.txt")
def test_case():
    ...
```

### Golden failure status

Golden mismatches are reported with their own `G`/yellow progress status and a
separate summary section instead of an ordinary red `F`. This makes it easy to
tell "only golden files need restaging" apart from "the code is broken" when
both kinds of failure are present:

```text
FG
...
=========================== golden mismatch ============================
GOLDEN tests/test_report.py::test_report: tests/test_report/test_report.txt
...
=========================== short test summary info ============================
FAILED tests/test_other.py::test_other
1 failed, 1 golden mismatch in 0.06s
```

The status is configurable from the command line or `pyproject.toml`. The
category is a singular noun; the plugin pluralizes it in the final summary.

| Command line | Ini option | Default |
| --- | --- | --- |
| `--golden-status-letter` | `shiny_golden_status_letter` | `G` |
| `--golden-status-category` | `shiny_golden_status_category` | `golden mismatch` |
| `--golden-status-word` | `shiny_golden_status_word` | `GOLDEN` |
| `--golden-status-color` | `shiny_golden_status_color` | `yellow` |
| `--no-golden-status` | `shiny_golden_status = false` | enabled |

Set the color to `none` to keep the status but disable its markup.

Downstream plugins can detect golden failures without parsing tracebacks:

```python
from pytest_shiny import is_golden_failure


def pytest_runtest_logreport(report):
    if is_golden_failure(report):
        ...
```

The report also carries `pytest-shiny.golden-failure` and, when available,
`pytest-shiny.golden-file`, `pytest-shiny.golden-message`,
`pytest-shiny.golden-context`, and `pytest-shiny.golden-diff` entries in
`report.user_properties`. This metadata survives pytest-xdist serialization and
is used to recreate the colored diff on the controller process.

### Failure output

Mismatches print only the rendered diff by default, preceded by a concise
golden-file message with the file path and how to stage the update. The exception
traceback is suppressed because it only points at the golden-file harness rather
than the code under test. To include the full `STORED` and `COMPUTED` snapshots
before the diff as well, use:

```bash
pytest --golden-show-stored-computed
```

This can also be enabled with `shiny_golden_show_stored_computed = true` in the
pytest ini options. It affects both terminal output and the Markdown failure
output files.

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

By default, a successful test run writes the captured output to the golden
file. The test fails if that differs from the staged version. Accept the change
by staging the file:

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

### Compare without writing

By default, a mismatch updates the worktree file as well as failing the test. To
compare against the staged version without touching the worktree, use:

```bash
pytest --golden-no-write
```

In this mode, mismatches still print the diff and fail, missing golden files are
not created, and a worktree file that happens to match the staged version is
left as-is. This is useful in CI and while iterating, when you want to inspect
failures before deliberately regenerating files. It can also be enabled with
`shiny_golden_no_write = true` in the pytest ini options. `--golden-no-write`
cannot be combined with `--stage-golden` or `--regen-golden`.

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

When an ordinary test fails during the call phase (i.e., raises an exception),
the plugin writes a Markdown file with the traceback and captured output. Golden
failures use the same files but contain the concise golden message and diff
under a `GOLDEN FILE` section instead of a traceback:

```text
tests/failure_outputs/<test path>.md
```

These files are removed automatically when the test stops failing. At session
end, files that do not correspond to a test collected in that session are also
removed, so deleting or renaming a test does not leave its failure output behind.
Cleanup is skipped when collection fails, and is left to the controller process
under pytest-xdist. Empty directories are cleaned up as well.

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
