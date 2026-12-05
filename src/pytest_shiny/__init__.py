"""Golden-file testing for pytest.

The plugin is registered automatically through the ``pytest11`` entry point.
The public API is intentionally small: use the ``golden_file`` fixture in your
tests, or the ``golden_file`` decorator/marker, and catch
:class:`GoldenFileError` if you need to.  Downstream pytest plugins can use
:func:`is_golden_failure` to distinguish golden failures from other failures.
"""

from __future__ import annotations

from .plugin import GoldenFileError, golden_file, is_golden_failure

__all__ = ["GoldenFileError", "golden_file", "is_golden_failure"]
