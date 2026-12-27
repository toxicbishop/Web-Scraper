"""Run database migrations with python -m models.schema."""
from models.db import init_db
from models.migrations import REVISIONS


if __name__ == "__main__":
    init_db()
    print(f"Schema at revision {len(REVISIONS)}")
