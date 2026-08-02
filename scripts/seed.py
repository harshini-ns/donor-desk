"""
Local dev/demo seed script. Run:

    python scripts/seed.py "/path/to/Donation data.xlsx"

The spreadsheet is never committed to git (see .gitignore) — this script is
how the data gets into the local SQLite DB for development or a live demo.
For production, the same import runs via the /admin/import upload route.
"""
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.db import init_db
from app.importer import run_import


def main():
    if len(sys.argv) < 2:
        print("Usage: python scripts/seed.py <path-to-xlsx>")
        sys.exit(1)

    xlsx_path = sys.argv[1]
    if not os.path.exists(xlsx_path):
        print(f"File not found: {xlsx_path}")
        sys.exit(1)

    init_db()
    stats = run_import(xlsx_path, reset=True)
    print(f"Imported {stats['donations']} donations for {stats['donors']} donors.")
    print(f"Raised {stats['flags']} review flags for Jonathan to look at.")


if __name__ == "__main__":
    main()
