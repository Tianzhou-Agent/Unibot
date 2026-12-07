from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.plugins.se.support import SeHost, se_host


@pytest.fixture
def se(tmp_path: Path) -> Iterator[SeHost]:
    with se_host(tmp_path) as host:
        yield host
