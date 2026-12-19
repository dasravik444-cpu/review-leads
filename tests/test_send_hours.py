"""AR's sending hours (Ravik, 18-19 December 2026): India time, Monday to Saturday, about 72% of the e-mails between
9 AM and 5 PM; follow-ups and what is left over 7-9 AM and 5-8 PM; nothing at night or on Sunday; never more than
max_per_24h in any 24 hours, as before."""
from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

from test_outreach import IST, Clock, SmtpWorld, cfg_with, lead, runner, sheet_with, ts

from leadgen.config import load_config
from leadgen.outreach.engine import edge_weight
from leadgen.outreach.store import OutreachStore

ROOT = Path(__file__).resolve().parent.parent


def test_the_india_campaign_s_hours():
    e = load_config(str(ROOT / "config" / "in" / "outreach.toml"))["outreach"]["email"]
    assert (e["window_start"], e["window_end"], e["edge_start"], e["edge_end"], e["core_share"]) == \
        ("09:00", "17:00", "07:00", "20:00", 0.72)
    assert abs(8 / (8 + 5 * edge_weight(e)) - 0.72) < 1e-9


def test_a_week_of_the_plan_sends_most_in_9_to_5_none_at_night_or_on_sunday(tmp_path):
    _sess, client = sheet_with([lead(i, f"Cafe {i}", email=f"hello@cafe{i}.in", priority="High") for i in range(1, 900)])
    clock, log = Clock(ts(2026, 12, 13, 0, 5)), []
    smtp = SmtpWorld(fail=lambda msg: log.append(clock.t))
    store = OutreachStore(str(tmp_path / "o.sqlite"))
    cfg = cfg_with()
    cfg["outreach"]["email"].update({"plan": [[12, 50]], "plan_then": [12, 50], "max_per_24h": 100, "max_per_run": 40,
                                     "window_start": "09:00", "window_end": "17:00", "edge_start": "07:00",
                                     "edge_end": "20:00", "core_share": 0.72, "follow_up_days": [4, 9],
                                     "days": ["mon", "tue", "wed", "thu", "fri", "sat"], "min_gap_seconds": 20,
                                     "max_gap_seconds": 30})
    for d in range(14):                                       # Sunday 13 to Saturday 26 December, a run every hour
        day = datetime(2026, 12, 13, tzinfo=IST) + timedelta(days=d)
        for h in range(24):
            clock.t = max(clock.t, ts(day.year, day.month, day.day, h, 5))
            runner(cfg, store, client, clock, smtp).run()
    times = [datetime.fromtimestamp(t, IST) for t in log]
    assert times
    core, per_day = 0, {}
    for t in times:
        m = t.hour * 60 + t.minute
        assert t.weekday() != 6 and 7 * 60 <= m < 20 * 60, t
        core += 9 * 60 <= m < 17 * 60
        per_day[t.date()] = per_day.get(t.date(), 0) + 1
    assert 0.65 <= core / len(times) <= 0.8, core / len(times)
    assert max(per_day.values()) <= 100 and sorted(per_day.values())[2] >= 90       # the day's 100, as before
