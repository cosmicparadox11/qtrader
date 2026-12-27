"""Check handoff files by hand.

uv run scripts/check_handoff.py [--no-db] handoffs/T-2026-0001.technicals.yaml
"""

import argparse
import sys
from datetime import UTC, datetime
from pathlib import Path

from qtrader import db
from qtrader.harness.handoff import check_handoff
from qtrader.paths import ROOT


def main() -> int:
    parser = argparse.ArgumentParser(description="Check handoff files.")
    parser.add_argument("files", nargs="+", type=Path)
    parser.add_argument("--no-db", action="store_true", help="skip the checks against stored prices")
    options = parser.parse_args()

    failed = False
    for path in options.files:
        now = datetime.now(UTC)
        if options.no_db:
            problems = check_handoff(path, ROOT, now)
        else:
            with db.connect() as connection:
                problems = check_handoff(path, ROOT, now, connection)
        print(f"{'FAIL' if problems else 'PASS'}  {path}")
        for problem in problems:
            print(f"      {problem}")
        failed |= bool(problems)
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
