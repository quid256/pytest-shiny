from __future__ import annotations

import pytest


@pytest.mark.golden_file(diff_levels=[r"[ \t]*([0-9A-Fa-f]+):"])
def test_self_golden() -> None:
    print("00000000: ADD RA, 0")
    print("00000001: ADD RA, RB")
