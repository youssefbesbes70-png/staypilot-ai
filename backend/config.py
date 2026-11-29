import os
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
FRONTEND_DIR = PROJECT_ROOT / "frontend"
DATA_DIR = PROJECT_ROOT / "data"


def database_path() -> Path | str:
    if url := os.getenv("DATABASE_URL"):
        return url
    return PROJECT_ROOT / Path(os.getenv("STAYPILOT_DB_PATH", "data/staypilot.db"))
