"""The India campaign: premium cafés, restaurants, bars, bakeries, salons and gyms in the big cities, their own tabs in
the Sheet, only businesses with their own website or Instagram, no budget eateries or chains. Synthetic data only."""
from __future__ import annotations

import glob
import itertools
from pathlib import Path

import tomllib
from conftest import make_config

from leadgen import country, market
from leadgen.config import load_config
from leadgen.db import DB
from leadgen.geo import haversine_km
from leadgen.quality import has_name_word, is_chain
from leadgen.report import sheet_condition

ROOT = Path(__file__).resolve().parent.parent


def city_files() -> list[str]:
    return [f for f in sorted(glob.glob(str(ROOT / "config" / "in" / "*.toml")))
            if not Path(f).name.startswith("_") and Path(f).stem not in ("fleet", "outreach")]


def test_india_is_the_default_market_and_us_stays_one_setting_away(monkeypatch):
    monkeypatch.delenv("MARKET", raising=False)
    assert market.current().code == "in" and market.current({"MARKET": "us"}).code == "us"
    assert market.current({"MARKET": "US "}).code == "us" and market.current({"MARKET": "mars"}).code == "in"


def test_india_city_files_premium_five_kinds_own_tabs_and_no_overlap():
    files = city_files()
    assert len(files) == 16
    cfgs = [load_config(f) for f in files]
    for cfg in cfgs:
        assert cfg["campaign"]["country"] == "IN" and country.active().code == "IN"
        assert cfg["campaign"]["timezone"] == "Asia/Kolkata"
        # 1 December 2026: every kind of business that buys ad campaigns too (clinics: the medical clinic robot's)
        assert {c["key"] for c in cfg.categories} == {"restaurant", "cafe", "bar", "salon", "gym", "bakery", "hotel",
                                                      "auto", "pets", "entertainment", "retail", "education",
                                                      "realestate", "home", "fashion", "events"}
        sh = cfg["sheets"]
        assert (sh["leads_tab"], sh["plan_tab"], sh["report_tab"]) == ("India Leads", "", "India Daily Report")
        assert sh["require_presence"] == ["website", "instagram"]
        assert cfg["plan"]["order"] == "center_out"
        # Bengaluru: a 7-day campaign; the others about 1,000 businesses a day, as many days as that takes
        assert (cfg["plan"]["days"], cfg["plan"]["daily_target"]) == (
            (7, "auto") if cfg["campaign"]["id"] == "in-bengaluru" else ("auto", 1000))
    assert len({c["campaign"]["id"] for c in cfgs}) == len({c["campaign"]["lead_id_prefix"] for c in cfgs}) == 16
    for a, b in itertools.combinations(cfgs, 2):        # a business never belongs to two cities
        d = haversine_km(*a["area"]["center"], *b["area"]["center"])
        assert d >= a["area"]["radius_km"] + b["area"]["radius_km"], (a["campaign"]["id"], b["campaign"]["id"])
    fleet = tomllib.loads((ROOT / "config" / "in" / "fleet.toml").read_text(encoding="utf-8"))
    assert fleet["cities"][:5] == ["bengaluru", "kolkata", "chennai", "delhi", "mumbai"]
    assert sorted(fleet["cities"]) == sorted(Path(f).stem for f in files)


M_DAY = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


def test_india_outreach_has_its_own_tabs_no_prices_and_runs_every_day():
    cfg = load_config(str(ROOT / "config" / "in" / "outreach.toml"))
    o = cfg["outreach"]
    assert o["tabs"]["outreach"] == "India Outreach" and o["tabs"]["whatsapp"] == "India WhatsApp Queue"
    assert o["tabs"]["dnc"] == "Do Not Contact"                      # shared with the US: a "no" counts everywhere
    # no price in what businesses read (15 October 2026): the offer line says what we do
    assert o["offer"] == "We also track your new Google reviews every month."
    assert o["email"]["enabled"] is True                             # on since 11 October 2026
    assert o["email"]["days"] == ["mon", "tue", "wed", "thu", "fri", "sat"]          # 18 Dec 2026: not on Sundays
    e = o["email"]
    # your sending plan (21 December 2026): at most 50 a day per Gmail account, evenly
    from leadgen.outreach import plan as P

    totals = [round(P.allowed(e["plan"], e["plan_then"], h)) for h in (6, 12, 18, 24, 48, 72, 96)]
    assert totals == [15, 30, 45, 60, 130, 210, 300]     # 22-23 Dec 2026: 60, 70, 80, 90, then 100 a day
    assert e["max_per_24h"] == 100                                   # your ceiling, follow-ups included
    assert [round(P.allowed(e["new_account_plan"], e["plan_then"], h)) for h in (48, 96, 144)] == [14, 39, 89]
    assert e["pdf_on_first"] is False and e["pdf_on_follow_ups"] is True and 3 <= e["follow_up_days"][0] <= 5
    # the bounce brakes stop a bad batch, not a normal day: at ~9% bounces a whole day's e-mails still go out
    assert (e["pause_bounce_rate"], e["pause_min_sends"], e["pause_min_bounces"]) == (0.12, 60, 8)
    assert e["max_bounces_per_day"] >= 0.09 * e["max_per_24h"] and e["bounce_pause_hours"] == 12
    assert e["min_gap_seconds"] >= 60 and e["spread_minutes"] * 60 <= e["run_budget_minutes"] * 60
    assert e["max_per_run"] * e["min_gap_seconds"] <= e["run_budget_minutes"] * 60     # a full catch-up run fits too
    # 18-19 Dec 2026: about 72% of the e-mails 9 to 5 India time, follow-ups and leftovers 7-9 AM and 5-8 PM
    assert (e["window_start"], e["window_end"], e["edge_start"], e["edge_end"]) == ("09:00", "17:00", "07:00", "20:00")
    assert e["core_share"] == 0.72
    from leadgen import market as M

    m = M.MARKETS["in"]                                         # the robot's e-mail runs agree with the campaign
    assert m.email_hours == (7.0, 20.0) and [M_DAY[d] for d in m.email_days] == e["days"]
    w = o["whatsapp"]
    assert w["include_mobiles"] is True and w["include_landlines"] is True     # every phone number is tried
    assert (w["start_per_day"], w["step"], w["step_every_days"], w["max_per_day"]) == (10, 5, 1, 40)
    assert "{sender_postal_address}" not in o["email"]["footer"]


def test_budget_places_and_chains_are_left_out_but_similar_names_are_kept():
    cfg = load_config(str(ROOT / "config" / "in" / "kolkata.toml"))
    words, chains = cfg["filters"]["exclude_name_words"], cfg["filters"]["exclude_chains"]
    for name, word in [("Sharma Mess", "mess"), ("Kolkata Momos", "momo"), ("Mukherjee Tea Stall", "tea stall"),
                       ("Glamour Beauty Parlour", "beauty parlour"), ("Punjabi Dhaba", "dhaba"),
                       ("Royal Wine Shop", "wine shop")]:
        assert has_name_word(name, words) == word, name
    for name in ("Messy Kitchen", "Olive Bar & Kitchen", "The Salon Studio", "Momoyama Japanese", "Paanch Tara Bistro"):
        assert has_name_word(name, words) is None, name
    assert is_chain("Starbucks Coffee - Park Street", chains) == "starbucks"
    assert is_chain("Domino's Pizza", chains) == "domino"
    assert is_chain("Cafe Coffee Day", chains) == "cafe coffee day"
    assert is_chain("The Barista Lounge", chains) is None              # an independent café with a common word


def test_only_businesses_with_their_own_website_or_instagram_go_to_the_sheet(tmp_path):
    cfg = make_config(sheets={"require_any": ["email", "whatsapp", "phone"], "require_presence": ["website", "instagram"]})
    db = DB(str(tmp_path / "kolkata.sqlite"))
    places = {"own-site": "https://www.olivebarandkitchen.in/", "zomato-only": "https://www.zomato.com/kolkata/x",
              "insta": None, "nothing": None, "linktree": "https://linktr.ee/somecafe", "site-no-contact": "https://a.in/"}
    for key, site in places.items():
        db.insert_place({"key": key, "name": key, "provider": "overture", "website": site, "found_date": "2026-10-10",
                         "qualified": 1})
        if key != "site-no-contact":
            db.add_contact(key, "phone", "+919830012345", source="website", confidence="high")
    db.add_contact("insta", "instagram", "https://www.instagram.com/insta_cafe/", source="website", confidence="high")
    db.conn.commit()
    keys = {r["key"] for r in db.q(f"SELECT key FROM places WHERE {sheet_condition(cfg)}")}
    assert keys == {"own-site", "insta"}
    plain = make_config(sheets={"require_any": ["email", "whatsapp", "phone"]})     # the US: any reachable business
    assert {r["key"] for r in db.q(f"SELECT key FROM places WHERE {sheet_condition(plain)}")} == set(places) - {"site-no-contact"}
