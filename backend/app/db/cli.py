"""Small local schema bootstrap command; no server or ingestion worker is started."""

import argparse
import logging
from pathlib import Path

from app.core.errors import SteallerError
from app.db.database import Database


def main() -> int:
    parser = argparse.ArgumentParser(description="Initialize STEALLER's local SQLite database.")
    parser.add_argument("command", choices=["init"])
    parser.add_argument("--path", type=Path, default=Path("data/stealler.db"))
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    database = Database(args.path)
    try:
        database.initialize()
        print(f"Database ready: {database.path}")
        return 0
    except SteallerError as error:
        parser.exit(1, f"Error: {error}\n")
    finally:
        database.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
