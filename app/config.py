from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv


BACKEND_DIR = Path(__file__).resolve().parents[1]
PROJECT_DIR = BACKEND_DIR.parent

load_dotenv(BACKEND_DIR / ".env")

DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "mysql+pymysql://root:password@127.0.0.1:3306/three_chain_demo?charset=utf8mb4",
)

_DEFAULT_GENERATOR_CANDIDATES = [
    BACKEND_DIR / "three_chain_mock_generator_v2.py",
    PROJECT_DIR / "three_chain_mock_generator_v2.py",
    PROJECT_DIR / "Three_chain_mock_generator_v3" / "three_chain_mock_generator_v2.py",
]


def _resolve_generator_path() -> Path:
    configured = os.getenv("GENERATOR_PATH")
    if configured:
        return Path(configured).expanduser().resolve()

    for candidate in _DEFAULT_GENERATOR_CANDIDATES:
        if candidate.exists():
            return candidate.resolve()

    return _DEFAULT_GENERATOR_CANDIDATES[0].resolve()


GENERATOR_PATH = _resolve_generator_path()

