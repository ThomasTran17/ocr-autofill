from __future__ import annotations

import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


@pytest.fixture(scope="session")
def project_root() -> Path:
    return PROJECT_ROOT


@pytest.fixture(scope="session")
def sandbox_dir(project_root: Path) -> Path:
    path = project_root / "sandbox"
    if not path.is_dir():
        pytest.skip("sandbox/ không tồn tại (thư mục test local, đã gitignore)")
    return path
