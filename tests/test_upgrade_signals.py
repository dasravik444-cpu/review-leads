"""17 Dec 2026 upgrade of AR: the first e-mail's offer follows what the business's website shows, the line that says
what was seen, replies per offer, up to 10 Gmail accounts, the careful sending plan, a longer search on the laptop.
Offline, nothing is sent."""
from __future__ import annotations

import os
import sqlite3
import sys
from pathlib import Path

import pytest

from leadgen import country
from leadgen.config import load_config
from leadgen.outreach import templates as T
from leadgen.outreach.leads import Lead
from leadgen.outreach.store import OutreachStore

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))


@pytest.fixture()
def oc():
    cfg = load_config(str(ROOT / "config/in/outreach.toml"))
    country.set_active(cfg) if hasattr(country, "set_active") else None
    o = cfg["outreach"]
    o["sender"].update(name="Ravik", phone="+91 90000 00000")
    return o


def lead(category="salon", signals="", website="https://glowsalon.in", email="hi@glowsalon.in"):
    return Lead(key=f"k-{category}-{signals[:9]}-{website[-4:]}", lead_id="KOL-1", business="Glow Salon",
                category_key=category, category_label=category, emails=[email], website=website, signals=signals,
                area="Salt Lake")


def first(ld, o):
    return T.render(o["email"]["first_text_only"], T.context(ld, o, "en"))


def test_no_signal_reads_exactly_as_before(oc):
    text = first(lead(), oc)
    assert "I came across Glow Salon in Salt Lake. We run local Google, Instagram and WhatsApp ads" in text


def test_offer_follows_the_website(oc):
    assert T.offer_for(lead(signals="No online booking seen on website"), oc) == "receptionist"
    assert T.offer_for(lead("cafe", "No online booking seen on website"), oc) == ""
    assert T.offer_for(lead(signals="Runs Meta (Facebook/Instagram) ads\nNo chat seen on website"), oc) == "speed"
    assert T.offer_for(lead(website="", email="glowsalon@gmail.com"), oc) == "website"
    assert T.offer_for(lead(website="", email="hi@glowsalon.in"), oc) == ""
    assert T.offer_name(lead(), oc) == "ads"
    oc["email"]["signal_offers"] = False
    assert T.offer_for(lead(signals="No online booking seen on website"), oc) == ""


@pytest.mark.parametrize("category", ["salon", "gym", "cafe", "restaurant", "realestate", "education", "events",
                                      "auto", "pets", "hotel", "fashion", "home"])
@pytest.mark.parametrize("signals,website,email", [
    ("", "https://x.in", "hi@x.in"),
    ("No online booking seen on website\nNo chat seen on website", "https://x.in", "hi@x.in"),
    ("Runs Google Ads\nNo chat seen on website", "https://x.in", "hi@x.in"),
    ("", "", "glow.x@gmail.com")])
def test_every_first_email_stays_short_and_honest(oc, category, signals, website, email):
    ld = lead(category, signals, website, email)
    text = first(ld, oc)
    main = text.split("\nRavik\n")[0]
    assert len(main.split()) < 90, (len(main.split()), text)
    assert "{" not in text and "₹" not in text and "Rs" not in main.split()
    seen = main.split("\n\n")[1]
    if not signals and website:
        assert "website" not in seen and "online" not in seen.replace("Instagram", "")


def test_replies_are_counted_per_offer(tmp_path):
    import robot

    db = tmp_path / "outreach-in.sqlite"
    st = OutreachStore(str(db))
    st.conn.execute("ALTER TABLE threads DROP COLUMN offer")         # a memory from before the upgrade
    st.conn.close()
    st = OutreachStore(str(db))
    now = 1_800_000_000.0
    for i, offer in enumerate(["receptionist", "receptionist", "ads"]):
        st.conn.execute("INSERT INTO threads(email,lead_key,stage,step,first_sent,updated_at,offer) VALUES(?,?,?,?,?,?,?)",
                        (f"a{i}@x{i}.in", f"k{i}", "active", 1, now - 3600, now, offer))
    st.conn.execute("INSERT INTO replies(email,lead_key,kind,received_at) VALUES('a0@x0.in','k0','positive',?)", (now,))
    st.conn.commit() if not st.conn.isolation_level is None else None
    lines = robot.offer_lines([db], now)
    assert "  receptionist: 1 of 2 (50%)" in lines and "  ads: 0 of 1 (0%)" in lines


def test_ten_gmail_accounts(monkeypatch):
    import local_run
    import robot

    settings = {}
    for i, sfx in enumerate(local_run.ACCOUNT_SUFFIXES, 1):
        settings[f"OUTREACH_GMAIL_ADDRESS{sfx}"] = f"box{i}@gmail.com"
        settings[f"OUTREACH_GMAIL_APP_PASSWORD{sfx}"] = "abcdefghijklmnop"
    assert len(robot.gmail_accounts(settings)) == 10
    for k, v in settings.items():
        monkeypatch.setenv(k, v)
    assert len(local_run.gmail_accounts()) == 10


def test_safe_plan(monkeypatch, oc):
    from leadgen.outreach.engine import SAFE_PLAN, Outreach

    cfg = load_config(str(ROOT / "config/in/outreach.toml"))
    monkeypatch.setenv("SENDING_PLAN", "safe")
    o = Outreach(cfg, OutreachStore(":memory:"), use_sheet=False, live=False)
    assert o.o["email"]["max_per_24h"] == 40 and o.o["email"]["plan_then"] == SAFE_PLAN["plan_then"]
    monkeypatch.delenv("SENDING_PLAN")
    o = Outreach(cfg, OutreachStore(":memory:"), use_sheet=False, live=False)
    assert o.o["email"]["max_per_24h"] == 100


def test_laptop_searches_longer(monkeypatch):
    import robot

    job = robot.JOBS["leads"] if hasattr(robot, "JOBS") else None
    monkeypatch.setattr(robot, "ON_LAPTOP", True)
    assert robot.lead_minutes({"MARKET": "in"}) == 240
    monkeypatch.setattr(robot, "ON_LAPTOP", False)
    assert robot.lead_minutes({"MARKET": "in"}) == 180
    assert job is None or job.name == "leads"
