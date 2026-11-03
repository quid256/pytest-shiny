"""Golden-file regression testing for pytest.

The plugin is registered automatically through the ``pytest11`` entry point.
The public API is intentionally small: use the ``regression`` fixture in your
tests and catch :class:`RegressionError` if you need to.
"""

from __future__ import annotations

from .plugin import RegressionError, regression_test

__all__ = ["RegressionError", "regression_test"]
