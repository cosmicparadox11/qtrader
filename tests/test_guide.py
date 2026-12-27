"""docs/how-it-works.html must say what the desk really is. If one of these fails, update the page."""

import re

from qtrader.dashboard.server import PAGES
from qtrader.harness.settings import load_permissions
from qtrader.paths import DESK, ROOT
from qtrader.risk.settings import load_limits

GUIDE = (ROOT / "docs" / "how-it-works.html").read_text("utf-8")


def named(attribute):
    return [name for names in re.findall(rf'{attribute}="([^"]+)"', GUIDE) for name in names.split()]


def test_it_shows_every_agent_once_and_counts_them_right():
    roles = load_permissions().roles
    assert sorted(named("data-agents")) == sorted(roles)
    assert f"{len(roles)} AI agents" in GUIDE
    teams = re.findall(r'<div class="head"><strong>(\d+)</strong>.*?</dl>', GUIDE, re.DOTALL)
    assert sum(map(int, teams)) == len(roles)


def test_it_names_every_command_and_page():
    # /analyse is one analyst on one chart and starts no team
    commands = {path.name for path in (DESK / ".claude" / "skills").iterdir()} - {"analyse"}
    assert commands == set(re.findall(r"<code>/([a-z]+)</code>", GUIDE))
    assert named("data-page") == ["index" if page == "overview" else page for page in PAGES]


def test_it_gives_the_real_limits():
    limits = load_limits()
    shown = re.findall(r"<strong>([\d.]+)%</strong>", GUIDE)
    real = (
        limits.loss_at_stop_pct, limits.position_pct, limits.daily_loss_halt_pct, limits.drawdown_halt_pct,
    )  # fmt: skip
    assert shown == [str(value) for value in real]
