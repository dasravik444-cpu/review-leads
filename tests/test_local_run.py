"""Running on your own computer: keys from .env, which cities come next, office hours for the e-mails - in the US
(most tests here) and in India (the default market)."""
from __future__ import annotations

import importlib.util
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def us_market(monkeypatch):
    monkeypatch.setenv("MARKET", "us")       # these tests were written for the US; the India ones set MARKET=in


def pdf(text: str, edition: str = "") -> bytes:
    """A stand-in PDF: its text, and the edition in its title like marketing/build_pitch.py writes it."""
    title = f"Aurenflow: more Google reviews, edition {edition}" if edition else "Aurenflow"
    return f"%PDF-1.4 {text}\n<</Title ({title})>>".encode()


def edition(lr, suffix: str = "") -> str:
    return lr.pdf_edition(ROOT / "marketing" / f"pitch{suffix}.pdf")


def local_run():
    spec = importlib.util.spec_from_file_location("local_run", ROOT / "scripts" / "local_run.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["local_run"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_settings_are_read_without_overriding_and_the_key_file_is_found(tmp_path, monkeypatch):
    lr = local_run()
    monkeypatch.setattr(lr, "ROOT", tmp_path)
    for k in lr.KEYS + ("OUTREACH_NOTIFY_EMAIL", "PYTHONUTF8", "PYTHONIOENCODING"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("OUTREACH_SENDER_PHONE", "+1 512 555 0100")            # already set: wins over the file
    (tmp_path / "settings.txt").write_text('\ufeff# comment\nRQ_SHEET_ID="1AbC"\nOUTREACH_GMAIL_ADDRESS=me@gmail.com\n'
                                           "OUTREACH_SENDER_PHONE=+91 1\nOUTREACH_NOTIFY_EMAIL=\n", encoding="utf-8")
    (tmp_path / ".env").write_text("RQ_SHEET_ID=other\nOUTREACH_POSTAL_ADDRESS=1 Main St\n", encoding="utf-8")
    missing = lr.load_env(tmp_path / "settings.txt", tmp_path / ".env")
    assert os.environ["RQ_SHEET_ID"] == "1AbC" and os.environ["OUTREACH_SENDER_PHONE"] == "+1 512 555 0100"
    assert os.environ["OUTREACH_POSTAL_ADDRESS"] == "1 Main St"              # from the second file
    assert "OUTREACH_NOTIFY_EMAIL" not in os.environ                         # empty values are not set
    assert missing == ["GOOGLE_SERVICE_ACCOUNT_FILE", "OUTREACH_GMAIL_APP_PASSWORD"]
    # the key file is found in the secrets folder whatever its name; other .json files are not taken for it
    (tmp_path / "secrets").mkdir()
    (tmp_path / "secrets" / "notes.json").write_text('{"a": 1}', encoding="utf-8")
    key = tmp_path / "secrets" / "review-leads-123456-abc.json"
    key.write_text(json.dumps({"type": "service_account", "client_email": "x@y.iam.gserviceaccount.com"}), encoding="utf-8")
    assert "GOOGLE_SERVICE_ACCOUNT_FILE" not in lr.load_env(tmp_path / "settings.txt")
    assert os.environ["GOOGLE_SERVICE_ACCOUNT_FILE"] == str(key)


def test_cities_never_searched_come_first_then_the_oldest(tmp_path, monkeypatch):
    lr = local_run()
    monkeypatch.setattr(lr, "DATA", tmp_path)
    cities = ["austin", "miami", "boston", "denver"]
    for i, c in enumerate(["miami", "austin"]):                              # searched before: miami longest ago
        (tmp_path / f"{c}.sqlite").write_text("x")
        os.utime(tmp_path / f"{c}.sqlite", (1000 + i, 1000 + i))
    assert lr.next_cities(3, cities, done_elsewhere=[]) == ["boston", "denver", "miami"]
    assert lr.next_cities(3, cities, done_elsewhere=["boston"]) == ["denver", "boston", "miami"]
    monkeypatch.setattr(lr, "DATA", tmp_path / "empty")
    first = lr.next_cities(15)                                  # a new computer: cities not yet in the Sheet first
    assert len(first) == 15 and not set(first) & set(lr._fleet_file()["searched_on_github"])


def test_emails_only_in_us_working_hours():
    lr = local_run()
    chi = ZoneInfo("America/Chicago")
    assert lr.working_hours(datetime(2026, 10, 12, 10, 0, tzinfo=chi))[0]                     # Monday morning
    assert not lr.working_hours(datetime(2026, 10, 12, 7, 0, tzinfo=chi))[0]                  # too early
    assert not lr.working_hours(datetime(2026, 10, 10, 11, 0, tzinfo=chi))[0]                 # Saturday
    ist = ZoneInfo("Asia/Kolkata")
    assert lr.working_hours(datetime(2026, 10, 12, 21, 0, tzinfo=ist))[0]                     # 9 PM in India


def test_india_market_office_hours_cities_and_files(monkeypatch, tmp_path):
    monkeypatch.setenv("MARKET", "in")
    lr = local_run()
    ist = ZoneInfo("Asia/Kolkata")
    assert lr.working_hours(datetime(2026, 10, 12, 11, 0, tzinfo=ist)) == (True, "Monday 11:00 in India")
    assert lr.working_hours(datetime(2026, 10, 10, 17, 0, tzinfo=ist))[0]                     # Saturday too
    assert lr.working_hours(datetime(2026, 10, 11, 11, 0, tzinfo=ist))[0]                     # and Sunday
    assert not lr.working_hours(datetime(2026, 10, 12, 21, 0, tzinfo=ist))[0]                 # not at night
    assert lr.working_hours(datetime(2026, 10, 12, 7, 0, tzinfo=ist))[0]                       # from 7 AM
    assert not lr.working_hours(datetime(2026, 10, 12, 6, 30, tzinfo=ist))[0]                 # not before
    # e-mails (18-19 Dec 2026): 7 AM - 8 PM India time (mostly 9-5), Monday to Saturday (WhatsApp keeps the hours above)
    assert not lr.email_time(datetime(2026, 10, 12, 3, 0, tzinfo=ist))[0]
    assert not lr.email_time(datetime(2026, 10, 12, 6, 59, tzinfo=ist))[0]
    assert lr.email_time(datetime(2026, 10, 12, 7, 0, tzinfo=ist)) == (True, "Monday 07:00 in India")
    assert lr.email_time(datetime(2026, 10, 12, 19, 59, tzinfo=ist))[0]
    assert not lr.email_time(datetime(2026, 10, 12, 20, 0, tzinfo=ist))[0]
    assert lr.email_time(datetime(2026, 10, 10, 11, 0, tzinfo=ist))[0]                       # Saturday
    assert not lr.email_time(datetime(2026, 10, 11, 11, 0, tzinfo=ist))[0]                   # not on Sunday
    us = lr.markets.MARKETS["us"]
    assert us.is_email_time(datetime(2026, 10, 12, 3, 0, tzinfo=ist)) == us.is_working_time(datetime(2026, 10, 12, 3, 0, tzinfo=ist))
    assert lr.fleet()[:5] == ["bengaluru", "kolkata", "chennai", "delhi", "mumbai"]
    assert lr.conf("kolkata") == "config/in/kolkata.toml"
    assert all((ROOT / lr.conf(c)).is_file() for c in lr.fleet())
    monkeypatch.setattr(lr, "DATA", tmp_path)
    assert lr.attachment().name == "pitch-in.pdf"                    # the India PDF, not the US one
    calls = []
    monkeypatch.setattr(lr, "leadgen", lambda *a: calls.append(a) or 0)
    monkeypatch.setattr(lr, "email_time", lambda: (True, "Monday 11:00 in India"))
    args = {"dry_run": True, "now": False, "check": False, "max": None, "no_pdf": False, "copy_to": ""}
    lr.cmd_emails(type("A", (), args)())
    (cmd,) = calls
    assert cmd[cmd.index("--config") + 1] == "config/in/outreach.toml"
    assert cmd[cmd.index("--db") + 1] == str(tmp_path / "outreach-in.sqlite")        # its own memory of e-mails
    assert cmd[cmd.index("--attach") + 1].endswith("pitch-in.pdf")


def test_india_import_takes_the_india_pdf_only(tmp_path, monkeypatch):
    monkeypatch.setenv("MARKET", "in")
    lr = local_run()
    monkeypatch.setattr(lr, "DATA", tmp_path / "data")
    (tmp_path / "data").mkdir()
    downloads = tmp_path / "Download"
    downloads.mkdir()
    (downloads / "Aurenflow-India-overview.pdf").write_bytes(pdf("India", edition(lr, "-in")))
    (downloads / "Aurenflow-overview.pdf").write_bytes(pdf("US", edition(lr)))   # newer, but the US one
    os.utime(downloads / "Aurenflow-India-overview.pdf", (1, 1))
    a = type("A", (), {"folder": [str(downloads)], "dry_run": False})()
    assert lr.cmd_import(a) == 0                                             # a PDF and no lead list: fine
    assert (tmp_path / "data" / "attachment-in.pdf").read_bytes() == pdf("India", edition(lr, "-in"))
    assert not (tmp_path / "data" / "attachment.pdf").exists()
    # Since 28 November 2026 your copy is called aurenflow.india.pdf (not to be mixed up with older files there).
    (downloads / "aurenflow.india.pdf").write_bytes(pdf("India new", edition(lr, "-in")))
    assert lr.cmd_import(a) == 0
    assert (tmp_path / "data" / "attachment-in.pdf").read_bytes() == pdf("India new", edition(lr, "-in"))
    # 30 November 2026: the ads edition is called aurenflow-ads-india.pdf
    (downloads / "aurenflow-ads-india.pdf").write_bytes(pdf("India ads", edition(lr, "-in")))
    assert lr.cmd_import(a) == 0
    assert (tmp_path / "data" / "attachment-in.pdf").read_bytes() == pdf("India ads", edition(lr, "-in"))
    # 1 December 2026: the ads-first edition is called Aurenflow-AR-India-v2.pdf
    (downloads / "Aurenflow-AR-India-v2.pdf").write_bytes(pdf("India v2", edition(lr, "-in")))
    assert lr.cmd_import(a) == 0
    assert (tmp_path / "data" / "attachment-in.pdf").read_bytes() == pdf("India v2", edition(lr, "-in"))
    (downloads / "Aurenflow-AR-India-v3.pdf").write_bytes(pdf("India v3", edition(lr, "-in")))  # the newest copy wins
    assert lr.cmd_import(a) == 0
    assert (tmp_path / "data" / "attachment-in.pdf").read_bytes() == pdf("India v3", edition(lr, "-in"))
    # 1 December 2026: US lead lists in Download are left alone by India, which does not wait for the robot either
    (downloads / "leads-austin.zip").write_bytes(b"PK")
    monkeypatch.setattr(lr, "job_lock", lambda *a, **k: (_ for _ in ()).throw(AssertionError("waited")))
    monkeypatch.setattr(lr, "leadgen", lambda *a, **k: (_ for _ in ()).throw(AssertionError("imported")))
    assert lr.cmd_import(a) == 0


def test_an_old_edition_of_your_pdf_is_never_sent(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("MARKET", "in")
    lr = local_run()
    monkeypatch.setattr(lr, "DATA", tmp_path / "data")
    (tmp_path / "data").mkdir()
    newest = edition(lr, "-in")
    assert newest.startswith("IN-")
    # the copy imported before the PDF changed ($299-$399): no edition in it - the newest from the code goes out
    (tmp_path / "data" / "attachment-in.pdf").write_bytes(pdf("$299-$399"))
    assert lr.attachment() == ROOT / "marketing" / "pitch-in.pdf"
    # importing an old copy again: refused, and said so
    downloads = tmp_path / "Download"
    downloads.mkdir()
    (downloads / "Aurenflow-India-overview.pdf").write_bytes(pdf("$299-$399", "IN-2026-10-10"))
    assert lr.cmd_import(type("A", (), {"folder": [str(downloads)], "dry_run": False})()) == 0
    out = capsys.readouterr().out
    assert "is an older edition (IN-2026-10-10; the newest is " in out and "NOT used" in out
    assert (tmp_path / "data" / "attachment-in.pdf").read_bytes() == pdf("$299-$399")
    # the copy of the newest edition: used (it has your number)
    (downloads / "Aurenflow-India-overview (1).pdf").write_bytes(pdf("10,000", newest))
    lr.cmd_import(type("A", (), {"folder": [str(downloads)], "dry_run": False})())
    assert lr.attachment() == tmp_path / "data" / "attachment-in.pdf" and b"10,000" in lr.attachment().read_bytes()


def test_the_postal_address_is_needed_for_us_emails_only(tmp_path, monkeypatch):
    lr = local_run()
    for k in lr.KEYS:
        monkeypatch.setenv(k, "x")
    monkeypatch.delenv("OUTREACH_POSTAL_ADDRESS")
    monkeypatch.setattr(lr, "find_key_file", lambda: "key.json")
    assert lr.load_env(tmp_path / "none.txt") == ["OUTREACH_POSTAL_ADDRESS"]
    monkeypatch.setenv("MARKET", "in")
    assert lr.load_env(tmp_path / "none.txt") == []


def test_unknown_city_stops_before_any_work(capsys):
    lr = local_run()
    code = lr.cmd_leads(type("A", (), {"cities": "atlantis", "count": 3, "minutes": 1.0, "hunt_minutes": 0.0})())
    assert code == 2 and "atlantis" in capsys.readouterr().out


def test_with_several_keys_the_one_that_opens_the_sheet_is_used(tmp_path, monkeypatch):
    lr = local_run()
    monkeypatch.setattr(lr, "ROOT", tmp_path)
    for k in lr.KEYS + ("PYTHONUTF8", "PYTHONIOENCODING"):
        monkeypatch.setenv(k, "x")                  # restored afterwards ...
        monkeypatch.delenv(k)                       # ... and absent during the test
    (tmp_path / "secrets").mkdir()
    for name, email in (("a-other-business.json", "robot@other-1.iam.gserviceaccount.com"),
                        ("b-review-leads.json", "sheet-writer@review-leads-1.iam.gserviceaccount.com")):
        (tmp_path / "secrets" / name).write_text(json.dumps({"type": "service_account", "client_email": email}))
    (tmp_path / "settings.txt").write_text("RQ_SHEET_ID=1AbC\n", encoding="utf-8")
    asked = []
    monkeypatch.setattr(lr, "opens_sheet", lambda key, sheet: asked.append((key.name, sheet)) or key.name[0] == "b")
    lr.load_env(tmp_path / "settings.txt")
    assert os.environ["GOOGLE_SERVICE_ACCOUNT_FILE"] == str(tmp_path / "secrets" / "b-review-leads.json")
    assert asked == [("a-other-business.json", "1AbC"), ("b-review-leads.json", "1AbC")]
    assert [k.name for k in lr.key_files()] == ["a-other-business.json", "b-review-leads.json"]
    assert lr.key_email(tmp_path / "settings.txt") == ""


def test_import_takes_lead_lists_and_your_pdf_from_downloads(tmp_path, monkeypatch):
    lr = local_run()
    monkeypatch.setattr(lr, "DATA", tmp_path / "data")
    (tmp_path / "data").mkdir()
    downloads = tmp_path / "Download"
    downloads.mkdir()
    for name in ("leads-austin.zip", "leads-miami.csv", "plant-parlour-automation-1.json", "GuestEcho-overview (1).pdf"):
        (downloads / name).write_bytes(b"x")
    (downloads / "Qrated-overview.pdf").write_bytes(pdf("older name", edition(lr)))
    os.utime(downloads / "Qrated-overview.pdf", (2, 2))
    (downloads / "Aurenflow-overview.pdf").write_bytes(pdf("new name", edition(lr)))
    os.utime(downloads / "GuestEcho-overview (1).pdf", (1, 1))          # the old name, downloaded long ago
    assert lr.attachment().name == "pitch.pdf"                       # until your own PDF is imported
    calls = []
    monkeypatch.setattr(lr, "leadgen", lambda *args: calls.append(args) or 0)
    a = type("A", (), {"folder": [str(downloads)], "dry_run": False})()
    assert lr.cmd_import(a) == 0
    assert lr.attachment() == tmp_path / "data" / "attachment.pdf"
    assert lr.attachment().read_bytes() == pdf("new name", edition(lr))      # the newest of your PDFs
    public = tmp_path / "marketing" / "pitch.pdf"
    public.parent.mkdir()
    public.write_bytes(pdf("in the code", "US-2099-01-01"))                  # an update brought a new edition
    monkeypatch.setattr(lr, "ROOT", tmp_path)
    assert lr.attachment() == public                                         # the code's new PDF, never the old copy
    (cmd,) = calls
    assert cmd[0] == "import-leads" and [Path(f).name for f in cmd[3:]] == ["leads-austin.zip", "leads-miami.csv"]


def test_import_waits_for_the_robots_job_and_takes_the_pdf_at_once(tmp_path, monkeypatch, capsys):
    import threading

    lr = local_run()
    monkeypatch.setattr(lr, "DATA", tmp_path / "data")
    (tmp_path / "data").mkdir()
    downloads = tmp_path / "Download"
    downloads.mkdir()
    (downloads / "leads-austin.zip").write_bytes(b"x")
    (downloads / "GuestEcho-overview.pdf").write_bytes(pdf("new", edition(lr)))
    calls = []
    monkeypatch.setattr(lr, "leadgen", lambda *args: calls.append(args) or 0)
    a = type("A", (), {"folder": [str(downloads)], "dry_run": False})()
    done = []
    monkeypatch.setenv("ROBOT_JOB", "1")
    with lr.job_lock("emails"):                             # the robot is sending e-mails
        monkeypatch.delenv("ROBOT_JOB")
        t = threading.Thread(target=lambda: done.append(lr.cmd_import(a)))
        t.start()
        for _ in range(100):
            if "Waiting: e-mail sending (the robot, since" in capsys.readouterr().out:
                break
            time.sleep(0.05)
        else:
            raise AssertionError("the import did not say it waits")
        assert (tmp_path / "data" / "attachment.pdf").read_bytes() == pdf("new", edition(lr))   # the PDF did not wait
        assert not calls and t.is_alive()                                         # the Sheet part does
    t.join(10)
    assert done == [0] and calls and calls[0][0] == "import-leads"


def test_one_job_at_a_time_and_emails_paced_by_default(tmp_path, monkeypatch):
    lr = local_run()
    monkeypatch.setattr(lr, "DATA", tmp_path)
    monkeypatch.setenv("ROBOT_JOB", "1")
    with lr.job_lock("leads"):
        with pytest.raises(lr.Busy) as exc:                 # the robot's lead search holds it: a second job waits
            with lr.job_lock("emails"):
                pass
        assert str(exc.value).startswith("lead search (the robot, since ") and str(exc.value).endswith(" India time)")
    monkeypatch.delenv("ROBOT_JOB")
    with lr.job_lock("emails"):                             # free again afterwards
        assert "e-mail sending (typed by hand, since" in (tmp_path / "robot.lock").read_text()
    calls = []
    monkeypatch.setattr(lr, "leadgen", lambda *a: calls.append(a) or 0)
    monkeypatch.setattr(lr, "email_time", lambda: (True, "Monday 10:00 in Chicago"))
    args = {"dry_run": False, "now": False, "check": False, "max": None, "no_pdf": False, "copy_to": ""}
    run = lambda **k: lr.cmd_emails(type("A", (), {**args, **k})())  # noqa: E731
    run()
    assert "--max-emails" not in calls[-1] and "--attach" in calls[-1]          # this hour's share, PDF attached
    run(check=True)
    assert calls[-1][calls[-1].index("--max-emails") + 1] == "0"
    run(max=1, copy_to="me@example.com")
    assert calls[-1][calls[-1].index("--max-emails") + 1] == "1" and calls[-1][-1] == "me@example.com"


def test_hunt_starts_with_the_city_that_has_most_businesses_to_look_at(tmp_path, monkeypatch):
    from leadgen.db import DB

    lr = local_run()
    monkeypatch.setattr(lr, "DATA", tmp_path)
    now = 1.0
    for city, n in (("austin", 2), ("miami", 5), ("boston", 0)):
        db = DB(str(tmp_path / f"{city}.sqlite"))
        for i in range(n):
            db.conn.execute("INSERT INTO places(key,name,norm_name,provider,first_seen,updated_at,found_date,qualified) "
                            "VALUES(?,?,?,?,?,?,?,1)", (f"k{i}", f"B{i}", f"b{i}", "overture", now, now, "2026-10-10"))
        db.conn.commit()
        db.close()
    assert lr.not_yet_hunted(tmp_path / "miami.sqlite") == 5
    calls = []
    monkeypatch.setattr(lr, "leadgen", lambda *a: calls.append(a) or 0)
    assert lr.cmd_hunt(type("A", (), {"minutes": 60.0})()) == 0
    assert [c[2] for c in calls] == ["config/us/miami.toml", "config/us/austin.toml"]     # boston: nothing to do
    assert calls[0][-1] == "30"                                                            # half the time each


def test_a_test_email_lists_what_was_sent_and_claims_no_more_than_gmail_said(tmp_path, monkeypatch, capsys):
    lr = local_run()
    monkeypatch.setattr(lr, "DATA", tmp_path)
    monkeypatch.setattr(lr, "email_time", lambda: (True, "Friday 11:38 in Chicago"))

    def fake_leadgen(*args, result="sent"):
        with open(os.environ["OUTREACH_SENT_CSV"], "w", encoding="utf-8") as fh:
            fh.write("Lead ID,Business,To,Result,Subject\n")
            fh.write(f"HOU-00008,Houston Tea & Beverage,tea@example.com,{result},Google reviews for Houston Tea\n")
        return 0
    monkeypatch.setattr(lr, "leadgen", fake_leadgen)
    args = {"dry_run": False, "now": False, "check": False, "max": 1, "no_pdf": False, "copy_to": "me@example.com"}
    assert lr.cmd_emails(type("A", (), args)()) == 0
    out = capsys.readouterr().out
    assert "HOU-00008  Houston Tea & Beverage  ->  tea@example.com  [sent]" in out
    assert "Gmail also took a blind copy of each for me@example.com" in out and "went to" not in out
    monkeypatch.setattr(lr, "leadgen", lambda *a: fake_leadgen(*a, result="invalid"))
    lr.cmd_emails(type("A", (), args)())
    assert "blind copy" not in capsys.readouterr().out                    # nothing went out: no copy either


def campaign_db(path, start: str, open_searches: int, done_searches: int, days: int = 7, mapped: int = 0):
    """A city's memory file with a campaign plan: some searches done, some still open."""
    from leadgen.db import DB

    db = DB(str(path))
    for i in range(1, days + 1):
        db.conn.execute("INSERT INTO parts(id,name,status) VALUES(?,?,'pending')", (i, f"part {i}"))
    for i in range(open_searches + done_searches):
        db.conn.execute("INSERT INTO tasks(kind,key,status,part_id,created_at,updated_at) VALUES('search',?,?,1,0,0)",
                        (f"s{i}", "pending" if i < open_searches else "done"))
    for i in range(mapped):
        db.conn.execute("INSERT INTO open_places(id,release,name,lat,lng) VALUES(?,?,?,0,0)", (f"o{i}", "r", f"B{i}"))
    db.set_meta("start_date", start)
    db.conn.commit()
    db.close()


def test_a_city_campaign_under_way_runs_every_day_until_it_is_finished(tmp_path, monkeypatch):
    monkeypatch.setenv("MARKET", "in")
    lr = local_run()
    monkeypatch.setattr(lr, "DATA", tmp_path)
    today = datetime.now(ZoneInfo("Asia/Kolkata")).date().isoformat()
    assert lr.next_cities(1) == ["bengaluru"]                                    # nothing searched yet: your order
    campaign_db(tmp_path / "bengaluru.sqlite", today, open_searches=60, done_searches=40)
    assert lr.next_cities(1) == ["bengaluru"]                                    # day 1 of 7: Bengaluru again
    assert lr.next_cities(2) == ["bengaluru", "kolkata"]
    campaign_db(tmp_path / "chennai.sqlite", "2026-09-01", open_searches=5, done_searches=5)   # stuck for weeks
    assert lr.next_cities(1) == ["bengaluru"]
    (tmp_path / "bengaluru.sqlite").unlink()
    campaign_db(tmp_path / "bengaluru.sqlite", today, open_searches=0, done_searches=100)      # finished
    assert lr.next_cities(2) == ["kolkata", "delhi"]                           # chennai: left (stuck), searched before

    from leadgen.progress import city_progress

    state = city_progress(tmp_path / "chennai.sqlite", datetime(2026, 9, 3).date())
    assert state == {"day": 3, "days": 7, "searched_pct": 50, "open": 5, "mapped": 0, "unfinished": True}
    assert city_progress(tmp_path / "missing.sqlite") is None


def test_the_tablet_is_told_which_pdf_goes_into_the_whatsapp_chats(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("MARKET", "in")
    lr = local_run()
    monkeypatch.setattr(lr, "DATA", tmp_path)
    args = type("A", (), {"action": "pdf"})()
    assert lr.cmd_whatsapp(args) == 0
    assert capsys.readouterr().out.strip() == "marketing/pitch-in.pdf\tAurenflow-overview.pdf"   # the code's India PDF
    monkeypatch.setattr(lr, "attachment", lambda: lr.ROOT / "data" / "attachment-in.pdf")    # your copy once imported
    monkeypatch.setattr(lr.Path, "is_file", lambda self: True)
    assert lr.cmd_whatsapp(args) == 0 and capsys.readouterr().out.split("\t")[0] == "data/attachment-in.pdf"


def test_two_gmail_accounts_send_at_the_same_time_each_with_its_own_memory(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("MARKET", "in")
    lr = local_run()
    monkeypatch.setattr(lr, "DATA", tmp_path)
    monkeypatch.setattr(lr, "email_time", lambda: (True, "Sunday 20:00 in India"))
    for k, v in {"OUTREACH_GMAIL_ADDRESS": "one@gmail.com", "OUTREACH_GMAIL_APP_PASSWORD": "aaaa",
                 "OUTREACH_GMAIL_ADDRESS_2": "two@gmail.com", "OUTREACH_GMAIL_APP_PASSWORD_2": "bbbb"}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("OUTREACH_NOTIFY_EMAIL", raising=False)
    started = []

    class FakeProc:
        def __init__(self, cmd, cwd=None, env=None, stdout=None, stderr=None):
            started.append((cmd, env))
            stdout.write('{"status": "ok"}\n')
            with open(env["OUTREACH_SENT_CSV"], "w", encoding="utf-8") as fh:
                fh.write("Lead ID,Business,To,Result,Subject\n")
                fh.write(f"BLR-1,Cafe,x@{env['OUTREACH_GMAIL_ADDRESS'].split('@')[0]}.in,sent,Hi\n")

        def wait(self):
            return 0
    monkeypatch.setattr(lr.subprocess, "Popen", FakeProc)
    args = {"dry_run": False, "now": False, "check": False, "max": None, "no_pdf": True, "copy_to": "", "account": 0}
    assert lr.cmd_emails(type("A", (), args)()) == 0
    (cmd1, env1), (cmd2, env2) = started                     # both started before either is waited for
    assert env1["OUTREACH_GMAIL_ADDRESS"] == "one@gmail.com" and env2["OUTREACH_GMAIL_APP_PASSWORD"] == "bbbb"
    assert cmd1[cmd1.index("--db") + 1] == str(tmp_path / "outreach-in.sqlite")             # account 1: as before
    assert cmd2[cmd2.index("--db") + 1] == str(tmp_path / "outreach-in-2.sqlite")
    assert cmd1[cmd1.index("--lane") + 1] == "1/2" and "--no-whatsapp" not in cmd1           # WhatsApp: account 1
    lane2 = cmd2[cmd2.index("--lane"):]
    assert lane2 == ["--lane", "2/2", "--also-db", str(tmp_path / "outreach-in.sqlite"), "--no-whatsapp", "--tab-suffix", " 2"]
    assert cmd1[cmd1.index("--also-db") + 1] == str(tmp_path / "outreach-in-2.sqlite")    # each reads the other's memory
    assert env2["OUTREACH_NOTIFY_EMAIL"] == "one@gmail.com"                                  # reply alerts: account 1
    out = capsys.readouterr().out
    assert "=== Gmail account 2 (two@gmail.com) ===" in out and "x@two.in" in out and "from two@gmail.com" in out
    # one account only (a test e-mail from the second one): its own memory, its share, its credentials
    calls = []
    monkeypatch.setattr(lr, "leadgen", lambda *a: calls.append((a, os.environ["OUTREACH_GMAIL_ADDRESS"])) or 0)
    assert lr.cmd_emails(type("A", (), {**args, "account": 2, "max": 1})()) == 0
    (cmd, addr), = calls
    assert addr == "two@gmail.com" and cmd[cmd.index("--db") + 1].endswith("outreach-in-2.sqlite") and "2/2" in cmd
    assert lr.cmd_emails(type("A", (), {**args, "account": 3})()) == 2


def test_emails_resume_ends_a_sending_pause_of_every_account_and_gives_it_a_fresh_start(tmp_path, monkeypatch, capsys):
    from leadgen.outreach.store import OutreachStore

    monkeypatch.setenv("MARKET", "in")
    lr = local_run()
    monkeypatch.setattr(lr, "DATA", tmp_path)
    now = time.time()
    one, two = OutreachStore(str(lr.account_db(1))), OutreachStore(str(lr.account_db(2)))
    one.set("paused_until", now + 3600)
    one.set("pause_reason", "bounce rate 3/25 is too high - check the e-mail addresses")
    two.set("paused_until", now - 60)                          # its pause is over already
    lines = lr.resume_sending(now)
    assert len(lines) == 1 and lines[0].startswith("Gmail account 1:") and "bounce rate" in lines[0]
    assert float(one.get("paused_until")) == 0 and float(one.get("bounce_window_from")) == now
    assert two.get("bounce_window_from") is None
    assert lr.cmd_emails(type("A", (), {"resume": True})()) == 0
    assert "No Gmail account is paused" in capsys.readouterr().out
