"""Project folders. Everything the desk reads or writes sits under ROOT."""

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DESK = ROOT / "desk"  # the folder people open in Claude Code to run the desk
AGENTS = DESK / ".claude" / "agents"
CONFIG = ROOT / "config"
MIGRATIONS = ROOT / "db" / "migrations"

# Where runs, handoffs, briefs and the signing key are kept. A copy for trying things out can have its own.
HOME = Path(os.environ.get("QTRADER_HOME") or ROOT)
HOME_CONFIG = HOME / "config" if (HOME / "config").is_dir() else CONFIG

# The code and pages the tech team works on. A copy for trying things out can have its own.
CODE = HOME if (HOME / "qtrader").is_dir() and (HOME / "web").is_dir() else ROOT
