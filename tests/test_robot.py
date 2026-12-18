"""The robot's timetable (India time for the lead jobs; e-mails in the market's office hours: Chicago time for the
US, most tests here, and India time for India, the default), its records, status and update."""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import time
import zipfile
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

ROOT = Path(__file__).resolve().parent.parent
IST, CHI = ZoneInfo("Asia/Kolkata"), ZoneInfo("America/Chicago")


@pytest.fixture(autouse=True)
def us_market(monkeypatch):
    monkeypatch.setenv("MARKET", "us")       # no MARKET in the settings: the environment decides (India if unset)


def robot(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("robot", ROOT / "scripts" / "robot.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["robot"] = mod
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, "DATA", tmp_path / "data")
    monkeypatch.setattr(mod, "LOGS", tmp_path / "data" / "logs")
    monkeypatch.setattr(mod, "STATUS", tmp_path / "data" / "robot-status.json")
    monkeypatch.setattr(mod, "STOP", tmp_path / "data" / "robot.stop")
    monkeypatch.setattr(mod, "internet_ok", lambda: True)       # the tests never depend on this machine's internet
    return mod


def at(tz, *args) -> float:
    return datetime(*args, tzinfo=tz).timestamp()


def test_timetable_india_for_leads_chicago_for_emails(tmp_path, monkeypatch):
    r = robot(tmp_path, monkeypatch)
    # Saturday 10 Oct 2026, 13:05 in India: the lead search is due; no e-mails on a US Friday night/Saturday
    now = at(IST, 2026, 10, 10, 13, 5)
    assert r.pick_due(now, {}, {}).name == "update"                            # an update first, then the others
    assert r.pick_due(now, {"jobs": {"update": {"last_started": at(IST, 2026, 10, 10, 11, 0)}}}, {}).name == "leads"
    st = {"jobs": {"update": {"last_started": at(IST, 2026, 10, 10, 11, 0)},
                   "leads": {"last_started": at(IST, 2026, 10, 10, 13, 0, 30)},
                   "backup": {"last_started": at(IST, 2026, 10, 10, 0, 30)}}}
    assert r.pick_due(now, st, {}) is None                                      # done today
    assert r.pick_due(at(IST, 2026, 10, 10, 17, 31), st, {}).name == "hunt"
    # Monday 12 Oct 2026: 09:35 in Chicago (20:05 in India) the first e-mail run; 08:00 there nothing
    st["jobs"].update(hunt={"last_started": at(IST, 2026, 10, 12, 17, 30)}, leads={"last_started": at(IST, 2026, 10, 12, 13, 0)},
                      update={"last_started": at(IST, 2026, 10, 12, 11, 0)}, backup={"last_started": at(IST, 2026, 10, 12, 0, 30)})
    assert r.pick_due(at(CHI, 2026, 10, 12, 8, 0), st, {}) is None
    assert r.pick_due(at(CHI, 2026, 10, 12, 9, 36), st, {}).name == "emails"
    assert r.pick_due(at(CHI, 2026, 10, 10, 10, 0), {"jobs": {}}, {}).name != "emails"           # a US Saturday
    assert r.next_slot(r.jobs({})["emails"], at(CHI, 2026, 10, 9, 16, 0)) == datetime(2026, 10, 12, 9, 35, tzinfo=CHI)
    # switched off in settings.txt, and a job that found the lock taken waits 5 minutes
    assert r.pick_due(now, {}, {"ROBOT_LEADS": "no", "ROBOT_AUTO_UPDATE": "no"}).name == "backup"
    assert r.pick_due(now, {"jobs": {"leads": {"retry_at": now + 60}}}, {"ROBOT_AUTO_UPDATE": "no"}).name == "backup"
    assert r.command(r.jobs({})["leads"], {"ROBOT_CITIES_PER_DAY": "2"}) == (
        ["bash", "scripts/run.sh", "leads", "--count", "2", "--minutes", "60", "--hunt-minutes", "30"], 220)
    assert r.command(r.jobs({})["emails"], {})[0] == ["bash", "scripts/run.sh", "emails"]   # paced: this hour's share


def test_a_job_is_recorded_and_a_busy_lock_means_try_again_soon(tmp_path, monkeypatch):
    r = robot(tmp_path, monkeypatch)
    monkeypatch.setattr(r, "ROOT", tmp_path)
    monkeypatch.setattr(r, "command", lambda job, s: ([sys.executable, "-c", "print('working'); raise SystemExit(0)"], 1))
    r.run_job(r.jobs({})["hunt"], {})
    rec = json.loads(r.STATUS.read_text())["jobs"]["hunt"]
    assert rec["result"] == "ok" and rec["last_started"] <= time.time() and json.loads(r.STATUS.read_text())["running"] is None
    assert "working" in r.log_path().read_text()
    monkeypatch.setattr(r, "command", lambda job, s: ([sys.executable, "-c", "raise SystemExit(3)"], 1))
    r.run_job(r.jobs({})["leads"], {})
    rec = json.loads(r.STATUS.read_text())["jobs"]["leads"]
    assert "last_started" not in rec and rec["retry_at"] > time.time() + 200
    monkeypatch.setattr(r, "command", lambda job, s: ([sys.executable, "-c", "raise SystemExit(2)"], 1))
    r.run_job(r.jobs({})["emails"], {})
    assert json.loads(r.STATUS.read_text())["jobs"]["emails"]["result"].startswith("failed (exit code 2)")
    code = "import os; print('robot job:', os.environ.get('ROBOT_JOB'))"
    monkeypatch.setattr(r, "command", lambda job, s: ([sys.executable, "-c", code], 1))
    r.run_job(r.jobs({})["hunt"], {})
    assert "robot job: 1" in r.log_path().read_text()           # its Busy text says "the robot" (local_run)


def test_a_job_stopped_by_robot_off_runs_again_when_it_is_back_on(tmp_path, monkeypatch):
    r = robot(tmp_path, monkeypatch)
    monkeypatch.setattr(r, "command", lambda job, s: (["true"], 1))
    monkeypatch.setattr(r, "run_command", lambda *a, **k: 143)
    at = datetime(2026, 10, 9, 14, 0, tzinfo=IST).timestamp()   # an hour after the 13:00 lead search began
    r.save_status({"jobs": {"leads": {"last_started": at - 86400, "result": "ok"}}})
    r.run_job(r.jobs({})["leads"], {})
    rec = json.loads(r.STATUS.read_text())["jobs"]["leads"]
    assert rec["last_started"] == at - 86400 and rec["result"] == "stopped (robot off) - runs again when on"
    switches = {"ROBOT_AUTO_UPDATE": "no", "ROBOT_EMAILS": "no"}
    assert r.pick_due(at, r.load_status(), switches).name == "leads"      # today's slot is still due


def test_status_shows_jobs_and_the_leads_per_city(tmp_path, monkeypatch):
    r = robot(tmp_path, monkeypatch)
    from leadgen.db import DB
    from leadgen.outreach.store import OutreachStore

    (tmp_path / "data").mkdir()
    db = DB(str(tmp_path / "data" / "austin.sqlite"))
    now = time.time()
    for i in range(4):
        db.conn.execute("INSERT INTO places(key,name,norm_name,provider,first_seen,updated_at,found_date,qualified) "
                        "VALUES(?,?,?,?,?,?,?,1)", (f"k{i}", f"B{i}", f"b{i}", "overture", now, now, "2026-10-10"))
    for i, kind, value in [(0, "email", "a@b.com"), (1, "email", "c@d.com"), (0, "phone", "+15125550100"),
                           (1, "phone", "+15125550101"), (2, "phone", "+15125550102"), (3, "email", "x@y.com")]:
        conf = "low" if i == 3 else "high"                          # an unverified address does not count
        db.conn.execute("INSERT INTO contacts(place_key,kind,value,source,confidence,found_at) VALUES(?,?,?,?,?,?)",
                        (f"k{i}", kind, value, "website", conf, now))
    db.conn.commit()
    store = OutreachStore(str(tmp_path / "data" / "outreach.sqlite"))
    today = datetime.now(CHI).date().isoformat()
    store.conn.execute("INSERT INTO sends(email,lead_key,step,sent_at,day,status) VALUES('a@b.com','k0',1,?,?,'sent')", (now, today))
    store.conn.execute("INSERT INTO replies(email,kind,received_at) VALUES('a@b.com','positive',?)", (now,))
    store.conn.commit()
    r.save_status({"scheduler": {"heartbeat": now, "started": now, "version": "abc1234"},
                   "jobs": {"leads": {"last_started": now - 3600, "result": "ok"}}})
    text = r.status_text(now)
    assert "Robot: RUNNING" in text and "abc1234" in text
    row = next(line for line in text.splitlines() if line.startswith("austin"))
    assert row.split()[:6] == ["austin", "4", "2", "50%", "3", "75%"]
    assert "1 sent today" in text and "interested 1" in text
    r.save_status({"scheduler": {"heartbeat": now - 600}})
    assert "NOT RUNNING" in r.status_text(now)


def test_backup_keeps_the_last_seven(tmp_path, monkeypatch):
    r = robot(tmp_path, monkeypatch)
    (tmp_path / "data").mkdir()
    import sqlite3
    sqlite3.connect(tmp_path / "data" / "austin.sqlite").execute("CREATE TABLE t(x)").connection.commit()
    (tmp_path / "a-file").write_text("x")                                # cannot hold a folder: the next one is used
    monkeypatch.setattr(r, "BACKUP_DIRS", [tmp_path / "a-file" / "backups", tmp_path / "backups"])
    for day in range(1, 10):
        assert r.do_backup(at(IST, 2026, 10, day, 0, 30)).startswith("ok")
    zips = sorted(p.name for p in (tmp_path / "backups").glob("*.zip"))
    assert zips == [f"review-leads-2026-10-0{d}.zip" for d in range(3, 10)]
    assert zipfile.ZipFile(tmp_path / "backups" / zips[-1]).namelist() == ["austin.sqlite"]


def test_update_keeps_a_new_version_only_when_it_starts(tmp_path, monkeypatch):
    r = robot(tmp_path, monkeypatch)
    origin, work = tmp_path / "origin", tmp_path / "work"
    git = lambda cwd, *a: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=cwd,  # noqa: E731
                                         check=True, capture_output=True, text=True).stdout.strip()
    origin.mkdir()
    git(origin, "init", "-q", "-b", "main")
    (origin / "a.txt").write_text("1")
    git(origin, "add", ".")
    git(origin, "commit", "-q", "-m", "one")
    git(tmp_path, "clone", "-q", str(origin), str(work))
    monkeypatch.setattr(r, "ROOT", work)
    assert r.do_update() == ("ok: already the newest version", False)
    (origin / "a.txt").write_text("2")
    git(origin, "commit", "-q", "-am", "two")
    monkeypatch.setattr(r, "smoke_test", lambda: False)                  # the new version does not start
    result, updated = r.do_update()
    assert result.startswith("failed") and not updated and (work / "a.txt").read_text() == "1"
    monkeypatch.setattr(r, "smoke_test", lambda: True)
    git(work, "reset", "-q", "--hard", "HEAD")
    result, updated = r.do_update()
    assert updated and result.startswith("ok: updated") and (work / "a.txt").read_text() == "2"


def test_status_says_when_a_job_whose_time_has_passed_runs(tmp_path, monkeypatch):
    # switched on at 22:09 India time: the update ran, the e-mails run now, today's lead search and hunt follow
    r = robot(tmp_path, monkeypatch)
    monkeypatch.setattr(r, "email_settings", lambda *_: {"enabled": True})
    now = datetime(2026, 10, 9, 22, 16, tzinfo=IST).timestamp()
    r.save_status({"scheduler": {"heartbeat": now, "started": now - 420, "version": "abc1234"},
                   "running": {"job": "emails", "since": now - 420},
                   "jobs": {"update": {"last_started": now - 420, "result": "ok: already the newest version"},
                            "backup": {"last_started": now - 600, "result": "ok"}}})
    rows = {line[:13].strip(): line[81:] for line in r.status_text(now).splitlines()[6:11]}
    assert rows == {"Update": "Sat 10 Oct 11:00", "E-mails": "now (working on it)",
                    "Lead search": "next (today's time has passed)",
                    "E-mail hunt": "after that (today's time has passed)", "Backup": "Sat 10 Oct 00:30"}
    r.save_status({"scheduler": {"heartbeat": now}, "jobs": {"update": {"last_started": now - 420},
                                                           "emails": {"last_started": now - 60},
                                                           "leads": {"retry_at": now + 240}}})
    rows = {line[:13].strip(): line[81:] for line in r.status_text(now).splitlines()[5:10]}
    assert rows["Lead search"] == "Fri 09 Oct 22:20 (another job was running)"
    assert rows["E-mail hunt"] == "now (today's time has passed)"


def test_status_says_when_sending_is_paused_in_the_config(tmp_path, monkeypatch):
    r = robot(tmp_path, monkeypatch)
    now = datetime(2026, 10, 10, 11, 25, tzinfo=IST).timestamp()
    r.save_status({"scheduler": {"heartbeat": now}})
    e = {"enabled": False, "start_per_day": 15, "step": 5, "step_every_days": 3, "max_per_day": 40}  # the US pace
    monkeypatch.setattr(r, "email_settings", lambda *_: e)
    text = r.status_text(now)
    row = next(line for line in text.splitlines() if line.startswith("E-mails "))
    assert row.endswith("Mon 12 Oct 20:05 (09:35 Chicago) - sending PAUSED, reads replies only")
    assert "E-mails (sending PAUSED in config/us/_base.toml): none sent yet" in text
    e["enabled"] = True
    assert "PAUSED" not in r.status_text(now)
    assert r.email_settings is not None and r.daily_limit(7, e) == 25           # 15, +5 every 3 sending days


def test_status_says_why_a_job_failed_from_that_days_log(tmp_path, monkeypatch):
    r = robot(tmp_path, monkeypatch)
    monkeypatch.setattr(r, "email_settings", lambda *_: {"enabled": True})
    started = datetime(2026, 10, 10, 2, 5, tzinfo=IST).timestamp()
    r.log_path(started).write_text("\n".join([
        "01:06:10 [robot] E-mails: ok (1 min)",
        "02:05:01 [robot] E-mails: started",
        ">>> leadgen outreach --config config/us/outreach.toml --mode live",
        "{", ' "status": "ok",', ' "new": 0,', ' "notes": [',
        '  "could not read the Gmail inbox: error: b\'[AUTHENTICATIONFAILED] Invalid credentials\'",',
        '  "no e-mails this run: outside the sending window"', " ]", "}",
        "02:06:40 [robot] E-mails: failed (exit code 2) - see the log (2 min)",
        "11:00:02 [robot] Update: started"]) + "\n")
    r.save_status({"scheduler": {"heartbeat": started}, "jobs": {"emails": {
        "last_started": started, "result": "failed (exit code 2) - see the log"}}})
    text = r.status_text(started + 600)
    assert ("Why it failed (robot log shows more):\n  E-mails (Sat 10 Oct 02:05): could not read the Gmail inbox: "
            "error: b'[AUTHENTICATIONFAILED] Invalid credentials'") in text
    lines = ["Traceback (most recent call last):", '  File "x.py", line 1', "OSError: [Errno 28] No space left on device",
             "Done. The new leads are in your Google Sheet"]
    assert r.why_failed(['"notes": []', *lines]) == "OSError: [Errno 28] No space left on device"
    assert r.why_failed(["all fine"]) == ""


def test_india_timetable_lead_search_at_night_and_emails_9_to_5(tmp_path, monkeypatch):
    monkeypatch.setenv("MARKET", "in")
    r = robot(tmp_path, monkeypatch)
    assert r.market({}).code == "in" and r.market({"MARKET": "us"}).code == "us"   # settings.txt wins over the default
    # Sunday 11 Oct 2026: the backup at 00:30, the lead search at 01:00, then the e-mail hunt at 04:30
    done = {"backup": {"last_started": at(IST, 2026, 10, 11, 0, 30)}, "emails": {"last_started": at(IST, 2026, 10, 11, 0, 6)}}
    assert r.pick_due(at(IST, 2026, 10, 11, 0, 50), {"jobs": done}, {}) is None
    assert r.pick_due(at(IST, 2026, 10, 11, 1, 0, 30), {"jobs": done}, {}).name == "leads"
    done["leads"] = {"last_started": at(IST, 2026, 10, 11, 1, 0)}
    done["emails"] = {"last_started": at(IST, 2026, 10, 11, 4, 6)}
    assert r.pick_due(at(IST, 2026, 10, 11, 4, 31), {"jobs": done}, {}).name == "hunt"
    done["hunt"] = {"last_started": at(IST, 2026, 10, 11, 4, 31)}
    # the update at 06:30; e-mails (the owner, 18 Dec 2026) only 09:05 ... 16:05 India time, Monday to Saturday
    done["emails"] = {"last_started": at(IST, 2026, 10, 10, 16, 5)}          # Saturday's last run
    assert r.pick_due(at(IST, 2026, 10, 11, 6, 31), {"jobs": done}, {}).name == "update"
    done["update"] = {"last_started": at(IST, 2026, 10, 11, 6, 31)}
    assert r.pick_due(at(IST, 2026, 10, 11, 7, 6), {"jobs": done}, {}) is None
    assert r.pick_due(at(IST, 2026, 10, 11, 11, 6), {"jobs": done}, {}) is None     # Sunday: no e-mails
    mon = dict(done, **{k: {"last_started": at(IST, 2026, 10, 12, h, mi)}
                        for k, (h, mi) in {"backup": (0, 30), "leads": (1, 0), "hunt": (4, 31), "update": (6, 31)}.items()})
    assert r.pick_due(at(IST, 2026, 10, 12, 8, 30), {"jobs": mon}, {}) is None      # Monday, before 9
    assert r.pick_due(at(IST, 2026, 10, 12, 9, 6), {"jobs": mon}, {}).name == "emails"
    assert r.pick_due(at(IST, 2026, 10, 12, 9, 6), {"jobs": mon}, {"MARKET": "us"}) is None   # US: not now
    timetable = r.jobs({})
    assert timetable["emails"].times == tuple(f"{h:02d}:05" for h in range(9, 17))
    assert r.next_slot(timetable["emails"], at(IST, 2026, 10, 12, 16, 30)) == datetime(2026, 10, 13, 9, 5, tzinfo=IST)
    assert r.next_slot(timetable["emails"], at(IST, 2026, 10, 10, 16, 30)) == datetime(2026, 10, 12, 9, 5, tzinfo=IST)
    # up to 3 hours of lead search a day in India (it stops sooner once the day's share is done), 1 hour in the US
    assert r.command(timetable["leads"], {})[0][-4:] == ["--minutes", "180", "--hunt-minutes", "30"]
    assert r.command(timetable["leads"], {"ROBOT_LEAD_MINUTES": "90"})[1] == 90 + 40 + 20
    assert r.command(timetable["leads"], {"MARKET": "us"})[0][-3] == "60"
    assert [timetable[j].times[0] for j in ("update", "leads", "hunt", "backup")] == ["06:30", "01:00", "04:30", "00:30"]


def test_india_status_counts_india_cities_and_its_own_emails(tmp_path, monkeypatch):
    monkeypatch.setenv("MARKET", "in")
    r = robot(tmp_path, monkeypatch)
    from leadgen.db import DB
    from leadgen.outreach.store import OutreachStore

    (tmp_path / "data").mkdir()
    now = datetime(2026, 10, 10, 11, 0, tzinfo=IST).timestamp()
    for city in ("kolkata", "austin"):                                   # a US city searched before the switch
        db = DB(str(tmp_path / "data" / f"{city}.sqlite"))
        db.conn.execute("INSERT INTO places(key,name,norm_name,provider,first_seen,updated_at,found_date,qualified) "
                        "VALUES('k','B','b','overture',?,?,'2026-10-10',1)", (now, now))
        db.conn.commit()
        db.close()
    store = OutreachStore(str(tmp_path / "data" / "outreach-in.sqlite"))
    store.conn.execute("INSERT INTO sends(email,lead_key,step,sent_at,day,status) VALUES('a@b.in','k',1,?,'2026-10-10','sent')",
                       (now,))
    store.conn.commit()
    OutreachStore(str(tmp_path / "data" / "outreach.sqlite"))           # the US memory: not counted for India
    monkeypatch.setattr(r, "email_settings", lambda *_: {"enabled": False})
    r.save_status({"scheduler": {"heartbeat": now}, "jobs": {"emails": {"last_started": now - 1440, "result": "ok"}}})
    text = r.status_text(now)
    assert "Market: India" in text and "Chicago" not in text
    assert "Leads found on this tablet in India" in text
    cities = [line.split()[0] for line in text.splitlines() if line.startswith(("kolkata", "austin"))]
    assert cities == ["kolkata"]
    assert "E-mails (sending PAUSED in config/in/_base.toml): 1 sent today" in text
    row = next(line for line in text.splitlines() if line.startswith("E-mails "))
    assert row.endswith("Sat 10 Oct 11:05 - sending PAUSED, reads replies only")


def test_status_shows_the_city_campaign_under_way(tmp_path, monkeypatch):
    monkeypatch.setenv("MARKET", "in")
    r = robot(tmp_path, monkeypatch)
    from test_local_run import campaign_db

    (tmp_path / "data").mkdir()
    now = datetime(2026, 10, 12, 20, 0, tzinfo=IST).timestamp()
    campaign_db(tmp_path / "data" / "bengaluru.sqlite", "2026-10-10", open_searches=60, done_searches=40, mapped=1234)
    monkeypatch.setattr(r, "email_settings", lambda *_: {"enabled": True})
    r.save_status({"scheduler": {"heartbeat": now}})
    text = r.status_text(now)
    assert ("Lead campaign under way (the robot stays on it every evening until it is finished):\n"
            "  bengaluru: day 3 of 7, 40% of the city searched, 1,234 businesses of these kinds on the map (open data)") in text


def test_a_failed_job_runs_again_every_10_minutes_3_times_then_waits_for_its_next_time(tmp_path, monkeypatch):
    r = robot(tmp_path, monkeypatch)
    (tmp_path / "data").mkdir()
    monkeypatch.setattr(r, "run_command", lambda *a, **k: 1)          # the lead search fails (an outage)
    leads = r.jobs({})["leads"]
    for attempt in (1, 2, 3):
        r.run_job(leads, {})
        rec = r.load_status()["jobs"]["leads"]
        assert rec["fails"] == attempt and "again at" in rec["result"]
        assert time.time() + 9 * 60 < rec["retry_at"] < time.time() + 11 * 60
        assert "last_started" not in rec                                # the day's slot stays due
    r.run_job(leads, {})
    rec = r.load_status()["jobs"]["leads"]
    assert rec["fails"] == 0 and rec["last_started"] and rec["result"].startswith("failed")   # its next time
    r.run_job(r.jobs({})["emails"], {})                               # e-mail runs are retried the same way
    assert r.load_status()["jobs"]["emails"]["fails"] == 1
    monkeypatch.setattr(r, "run_command", lambda *a, **k: 0)
    r.run_job(r.jobs({})["emails"], {})
    assert r.load_status()["jobs"]["emails"]["fails"] == 0 and r.load_status()["jobs"]["emails"]["result"] == "ok"
    # an update that failed for want of internet is retried; one whose new version did not start is not
    monkeypatch.setattr(r, "do_update", lambda: ("failed: git pull: fatal: unable to access", False))
    r.run_job(r.jobs({})["update"], {})
    assert r.load_status()["jobs"]["update"]["fails"] == 1
    monkeypatch.setattr(r, "do_update", lambda: ("failed: version abc did not start cleanly - kept def", False))
    r.run_job(r.jobs({})["update"], {})
    assert r.load_status()["jobs"]["update"]["fails"] == 0


def test_before_a_job_the_robot_waits_for_the_internet_to_come_back(tmp_path, monkeypatch):
    r = robot(tmp_path, monkeypatch)
    (tmp_path / "data").mkdir()
    ran, beats = [], []
    states = iter([False, False, True])                              # down for two looks, then back
    assert r.wait_for_internet(600, heartbeat=lambda: beats.append(1), check=lambda: next(states),
                               sleep=lambda s: None)
    assert len(beats) == 2                                           # still reports in while it waits
    assert not r.wait_for_internet(0, check=lambda: False, sleep=lambda s: None)       # gone for good: no
    assert not r.wait_for_internet(600, should_stop=lambda: True, check=lambda: False, sleep=lambda s: None)
    monkeypatch.setattr(r, "wait_for_internet", lambda *a, **k: False)                  # still no internet
    monkeypatch.setattr(r, "run_command", lambda *a, **k: ran.append(a) or 0)
    r.run_job(r.jobs({})["hunt"], {})
    rec = r.load_status()["jobs"]["hunt"]
    assert not ran and rec["result"].startswith("failed: no internet connection") and rec["fails"] == 1
    # without internet: again in 30 minutes, 6 times (5 December 2026: the tablet offline from ~4:30 to 5:40)
    assert 29 * 60 < rec["retry_at"] - time.time() <= 30 * 60
    for _ in range(5):
        r.run_job(r.jobs({})["hunt"], {})
    rec = r.load_status()["jobs"]["hunt"]
    assert rec["fails"] == 6 and "again at" in rec["result"]
    r.run_job(r.jobs({})["hunt"], {})
    rec = r.load_status()["jobs"]["hunt"]
    assert rec["fails"] == 0 and rec["last_started"]                # given up after 3 hours: tomorrow's time


def test_status_shows_the_sending_plan_and_each_gmail_account(tmp_path, monkeypatch):
    monkeypatch.setenv("MARKET", "in")
    r = robot(tmp_path, monkeypatch)
    from leadgen.outreach.store import OutreachStore

    (tmp_path / "data").mkdir()
    now = datetime(2026, 10, 12, 4, 0, tzinfo=IST).timestamp()
    for name, n in (("outreach-in.sqlite", 3), ("outreach-in-2.sqlite", 2)):
        store = OutreachStore(str(tmp_path / "data" / name))
        for k in range(n):
            store.conn.execute("INSERT INTO sends(email,lead_key,step,sent_at,day,status) VALUES(?,?,1,?,'2026-10-12','sent')",
                               (f"a{k}@b.in", f"k{k}", now - 600))
        if name == "outreach-in.sqlite":
            store.set("plan_started", now - 7 * 3600)               # 7 hours into the plan
        store.conn.commit()
    e = {"enabled": True, "plan": [[6, 50], [6, 75]], "plan_then": [12, 200], "max_per_24h": 450}
    monkeypatch.setattr(r, "email_settings", lambda *_: e)
    r.save_status({"scheduler": {"heartbeat": now}})
    text = r.status_text(now)
    assert "E-mails: 5 sent today, 5 in the last 24 hours, 5 in all (5 first e-mails)" in text
    assert ("Sending plan: hour 7, block 2 (75 e-mails in 6 hours); about 379 in the next 24 hours, per Gmail account "
            "(never more than 450 in 24 hours)") in text
    assert "Gmail account 1: 3 sent today" in text and "Gmail account 2: 2 sent today" in text
    assert "PAUSED" not in text and "Bounced lately" not in text and "today's limit" not in text
    # the bounce brake stopped account 2: status says until when and why, and which addresses bounced
    two = OutreachStore(str(tmp_path / "data" / "outreach-in-2.sqlite"))
    two.conn.execute("INSERT INTO sends(email,lead_key,step,sent_at,day,status,error) VALUES('gone@x.in','kx',1,?,"
                     "'2026-10-12','invalid','550 5.1.1 The email account that you tried to reach does not exist')", (now - 60,))
    two.set("paused_until", now + 12 * 3600)
    two.set("pause_reason", "bounce rate 3/40 is too high - check the e-mail addresses")
    text = r.status_text(now)
    assert "Sending plan: hour 7" in text and "today's limit" not in text
    assert "Gmail account 2: sending PAUSED until Mon 12 Oct 16:00 - bounce rate 3/40 is too high" in text
    assert "Bounced lately (never e-mailed again): gone@x.in (550 5.1.1 The email account that you tried to reach" in text
    # account 2 got a new Gmail address (29 November 2026): its own, slower plan, shown on its line
    two.set("slow_start", True)
    two.set("plan_started", now - 50 * 3600)                    # day 3 of the slow start
    two.set("paused_until", 0)
    e["new_account_plan"] = [[48, 60], [48, 100], [48, 150]]
    text = r.status_text(now)
    assert "Sending plan: hour 7, block 2" in text                 # account 1's plan as before
    assert ("Gmail account 2: 2 sent today, 2 in the last 24 hours; slow start for a new account: day 3, about 50 "
            "e-mails in the next 24 hours (400 a day from day 7)") in text


# ------------------------------------------------------------------ e-mails to the owner (1 December 2026)
def owner_setup(tmp_path, monkeypatch, last_sent: list[float]):
    monkeypatch.setenv("MARKET", "in")
    r = robot(tmp_path, monkeypatch)
    from leadgen.outreach.store import OutreachStore

    (tmp_path / "data").mkdir()
    for i, last in enumerate(last_sent, start=1):
        store = OutreachStore(str(tmp_path / "data" / ("outreach-in.sqlite" if i == 1 else f"outreach-in-{i}.sqlite")))
        store.conn.execute("INSERT INTO sends(email,lead_key,step,sent_at,day,status) VALUES('a@b.in','k',1,?,'d','sent')",
                           (last,))
        store.set("sender_address", f"acc{i}@gmail.com")
        store.conn.commit()
    settings = {"MARKET": "in", "OUTREACH_NOTIFY_EMAIL": "owner@gmail.com"}
    for i in range(1, len(last_sent) + 1):
        sfx = "" if i == 1 else f"_{i}"
        settings[f"OUTREACH_GMAIL_ADDRESS{sfx}"], settings[f"OUTREACH_GMAIL_APP_PASSWORD{sfx}"] = f"acc{i}@gmail.com", "pw"
    monkeypatch.setattr(r, "email_settings", lambda *_: {"enabled": True})
    sent = []
    return r, settings, sent, (lambda _s, subject, body: sent.append((subject, body)) or True)


def test_the_owner_gets_an_e_mail_when_a_gmail_account_stops_sending_and_when_it_sends_again(tmp_path, monkeypatch):
    now = at(IST, 2026, 12, 1, 15, 0)
    r, settings, sent, send = owner_setup(tmp_path, monkeypatch, [now - 600, now - 4 * 3600])
    st = {"scheduler": {"started": now - 2 * 86400}, "jobs": {"leads": {"last_finished": now - 10 * 3600}},
          "alerts": {"daily": "2026-12-01"}}
    alerts = r.owner_checks(now, st, settings, send)
    assert [s for s, _ in sent] == ["Gmail account 2 (acc2@gmail.com) has stopped sending"]   # account 1 is fine
    assert "no e-mail since Tue 01 Dec 11:00" in sent[0][1] and "ar check" in sent[0][1]
    st["alerts"] = alerts
    assert r.owner_checks(now + 900, st, settings, send) == alerts and len(sent) == 1   # once, not every 15 minutes
    # it sends again: one e-mail more, and the alert is over
    from leadgen.outreach.store import OutreachStore
    two = OutreachStore(str(tmp_path / "data" / "outreach-in-2.sqlite"))
    two.conn.execute("INSERT INTO sends(email,lead_key,step,sent_at,day,status) VALUES('c@d.in','k2',1,?,'d','sent')",
                     (now + 1200,))
    two.conn.commit()
    alerts = r.owner_checks(now + 1800, st, settings, send)
    assert sent[-1][0] == "Gmail account 2 (acc2@gmail.com) is sending again" and "quiet:2" not in alerts


def test_no_alarm_while_a_lead_search_runs_or_just_after_it(tmp_path, monkeypatch):
    now = at(IST, 2026, 12, 1, 14, 30)                 # a lead search started by hand in the sending hours
    r, settings, sent, send = owner_setup(tmp_path, monkeypatch, [now - 4 * 3600])
    st = {"scheduler": {"started": now - 2 * 86400}, "jobs": {}, "alerts": {"daily": "2026-12-01"},
          "running": {"job": "leads", "since": now - 3.4 * 3600}}
    r.owner_checks(now, st, settings, send)
    st["running"], st["jobs"] = None, {"leads": {"last_finished": now - 1800}}   # the search ended half an hour ago
    r.owner_checks(now, st, settings, send)
    st["jobs"]["leads"]["last_finished"] = now - 3.5 * 3600                       # ... 3.5 hours ago: really quiet
    r.owner_checks(now, st, settings, send)
    assert [s for s, _ in sent] == ["Gmail account 1 (acc1@gmail.com) has stopped sending"]
    sent.clear()
    r.owner_checks(now, {**st, "alerts": {"daily": "2026-12-01"}}, {**settings, "ROBOT_ALERTS": "no"}, send)
    assert sent == []                                                             # switched off in settings.txt


def test_a_daily_report_at_8_of_the_last_24_hours_and_an_e_mail_after_the_robot_was_down(tmp_path, monkeypatch):
    now = at(IST, 2026, 12, 2, 8, 5)
    r, settings, sent, send = owner_setup(tmp_path, monkeypatch, [now - 600, now - 900])
    from leadgen.outreach.store import OutreachStore

    one = OutreachStore(str(tmp_path / "data" / "outreach-in.sqlite"))
    for k, (status, ago) in enumerate([("sent", 2), ("sent", 3), ("invalid", 4), ("bounced", 5), ("sent", 30)]):
        one.conn.execute("INSERT INTO sends(email,lead_key,step,sent_at,day,status) VALUES(?,?,1,?,'d',?)",
                         (f"x{k}@y.in", f"k{k}", now - ago * 3600, status))      # the one 30 hours ago: not counted
    one.conn.execute("INSERT INTO threads(email,lead_key,business,stage,updated_at) VALUES('yes@cafe.in','k9','Leaf Cafe',"
                     "'replied',0)")
    for email, kind, ago in [("yes@cafe.in", "positive", 1), ("no@x.in", "negative", 2), ("old@x.in", "positive", 40)]:
        one.conn.execute("INSERT INTO replies(email,lead_key,kind,received_at) VALUES(?,?,?,?)",
                         (email, "k", kind, now - ago * 3600))
    one.conn.commit()
    st = {"scheduler": {"started": now - 86400}, "jobs": {"emails": {"result": "ok"}}, "alerts": {}}
    alerts = r.owner_checks(at(IST, 2026, 12, 2, 7, 50), st, settings, send)
    assert sent == []                                                             # before 8 in the morning
    alerts = r.owner_checks(now, st, settings, send)
    subject, body = sent[0]
    # account 1: 3 sent in 24 hours (+1 setup e-mail), 2 bounced; account 2: 1 sent
    assert subject == "last 24 hours: 4 sent, 2 delivered, 2 replies, 1 positive"
    assert "Gmail account 1 (acc1@gmail.com): 3 sent, 1 delivered, 2 bounced, 2 replies, 1 positive" in body
    assert "Gmail account 2 (acc2@gmail.com): 1 sent, 1 delivered, 0 bounced, 0 replies, 0 positive" in body
    assert "Positive replies - call them today:\n  Leaf Cafe <yes@cafe.in>" in body and "old@x.in" not in body
    assert "If it does not arrive one day" in body
    st["alerts"] = alerts
    r.owner_checks(now + 3600, st, settings, send)
    assert len(sent) == 1                                                         # once a day
    r.report_gap(now - 5 * 3600, now, settings, send)
    assert sent[-1][0] == "it had stopped for a while" and "Autostart ON" in sent[-1][1]


def test_send_alert_uses_the_next_gmail_account_when_the_first_cannot(tmp_path, monkeypatch):
    r = robot(tmp_path, monkeypatch)
    from leadgen.outreach.mailer import SendResult

    tried = []

    class Fake:
        def __init__(self, addr, pw):
            self.addr = addr

        def send(self, msg):
            tried.append((self.addr, msg["To"], msg["Subject"]))
            return SendResult("auth" if self.addr == "one@gmail.com" else "sent")

        def close(self):
            pass
    s = {"OUTREACH_GMAIL_ADDRESS": "one@gmail.com", "OUTREACH_GMAIL_APP_PASSWORD": "x",
         "OUTREACH_GMAIL_ADDRESS_2": "two@gmail.com", "OUTREACH_GMAIL_APP_PASSWORD_2": "y"}
    assert r.send_alert(s, "test", "body", sender_factory=Fake)
    assert tried == [("one@gmail.com", "one@gmail.com", "[AR] test"), ("two@gmail.com", "one@gmail.com", "[AR] test")]
    assert not r.send_alert({}, "test", "body", sender_factory=Fake)               # no Gmail set up: nothing


def test_robot_mail_sends_the_24_hour_report_now_and_says_where(tmp_path, monkeypatch, capsys):
    now = time.time()
    r, settings, sent, send = owner_setup(tmp_path, monkeypatch, [now - 600])
    monkeypatch.setattr(r, "read_settings", lambda: settings)
    got = []
    monkeypatch.setattr(r, "send_alert", lambda s, subject, body: got.append((subject, body)) or True)
    r.save_status({"alerts": {"daily": "2099-01-01"}})              # today's report already sent: mail sends it again
    assert r.mail_now() == 0
    out = capsys.readouterr().out
    assert "OUTREACH_NOTIFY_EMAIL in settings.txt: owner@gmail.com" in out and "Sent from: acc1@gmail.com" in out
    assert got and got[0][0].startswith("last 24 hours: ") and "SENT: [AR] last 24 hours" in out and "Spam" in out
    monkeypatch.setattr(r, "read_settings", lambda: {"MARKET": "in"})
    assert r.mail_now() == 2 and "No Gmail account" in capsys.readouterr().out


def test_no_alarm_for_an_account_that_sent_its_full_day_and_waits(tmp_path, monkeypatch):
    now = at(IST, 2026, 12, 2, 15, 0)
    r, settings, sent, send = owner_setup(tmp_path, monkeypatch, [now - 4 * 3600])
    from leadgen.outreach.store import OutreachStore

    one = OutreachStore(str(tmp_path / "data" / "outreach-in.sqlite"))
    for k in range(120):                               # 121 in the last 24 hours (a day of the old 400 plan)
        one.conn.execute("INSERT INTO sends(email,lead_key,step,sent_at,day,status) VALUES(?,?,1,?,'d','sent')",
                         (f"z{k}@y.in", f"z{k}", now - 20 * 3600))
    one.conn.commit()
    st = {"scheduler": {"started": now - 2 * 86400}, "jobs": {}, "alerts": {"daily": "2026-12-02"}}
    monkeypatch.setattr(r, "email_settings", lambda *_: {"enabled": True, "max_per_24h": 100})
    r.owner_checks(now, st, settings, send)
    assert sent == []                                  # 4 quiet hours, but its 100 for the day are already out
    monkeypatch.setattr(r, "email_settings", lambda *_: {"enabled": True, "max_per_24h": 400})
    r.owner_checks(now, st, settings, send)
    assert [s for s, _ in sent] == ["Gmail account 1 (acc1@gmail.com) has stopped sending"]


def test_no_daily_alarm_for_an_account_kept_below_gmails_own_limit(tmp_path, monkeypatch):
    now = at(IST, 2026, 12, 5, 15, 0)
    r, settings, sent, send = owner_setup(tmp_path, monkeypatch, [now - 4 * 3600])
    from leadgen.outreach.store import OutreachStore

    one = OutreachStore(str(tmp_path / "data" / "outreach-in.sqlite"))
    for k in range(19):                                # 20 in 24 hours: Gmail's share for this account, reached
        one.conn.execute("INSERT INTO sends(email,lead_key,step,sent_at,day,status) VALUES(?,?,1,?,'d','sent')",
                         (f"z{k}@y.in", f"z{k}", now - 10 * 3600))
    one.set("gmail_cap", 19)
    one.set("gmail_cap_at", now - 3600)
    one.conn.commit()
    monkeypatch.setattr(r, "email_settings", lambda *_: {"enabled": True, "max_per_24h": 100})
    r.owner_checks(now, {"scheduler": {"started": now - 2 * 86400}, "jobs": {}, "alerts": {"daily": "2026-12-05"}},
                   settings, send)
    assert sent == []                                  # waiting by plan, not stopped


def test_no_alarm_outside_the_sending_hours_and_only_sending_hours_count_as_quiet(tmp_path, monkeypatch):
    # The owner, 18 Dec 2026: e-mails 9 AM - 5 PM India time, Monday to Saturday. Saturday 19 Dec 16:30 was the last e-mail.
    last = at(IST, 2026, 12, 19, 16, 30)
    r, settings, sent, send = owner_setup(tmp_path, monkeypatch, [last])
    settings["ROBOT_DAILY_REPORT"] = "no"
    st = {"scheduler": {"started": last - 2 * 86400}, "jobs": {"emails": {"result": "failed: no internet"}},
          "alerts": {"daily": "2026-12-21"}}
    for when in (at(IST, 2026, 12, 19, 23, 0), at(IST, 2026, 12, 20, 13, 0), at(IST, 2026, 12, 21, 4, 0),
                 at(IST, 2026, 12, 21, 11, 0)):          # Saturday night, Sunday, Monday 4 AM, Monday 11 AM (2.5 hours)
        r.owner_checks(when, st, settings, send)
    assert sent == []
    r.owner_checks(at(IST, 2026, 12, 21, 12, 0), st, settings, send)       # 3.5 sending hours: Monday at noon
    assert [s for s, _ in sent] == ["Gmail account 1 (acc1@gmail.com) has stopped sending"]
    m = r.market(settings)
    assert r.sending_seconds(m, last, at(IST, 2026, 12, 21, 12, 0)) == 3.5 * 3600
    assert r.sending_seconds(m, at(IST, 2026, 12, 18, 8, 0), at(IST, 2026, 12, 19, 18, 0)) == 16 * 3600


def test_a_quiet_account_whose_runs_are_ok_is_reported_only_after_8_hours(tmp_path, monkeypatch):
    now = at(IST, 2026, 12, 9, 15, 0)
    r, settings, sent, send = owner_setup(tmp_path, monkeypatch, [now - 4 * 3600])
    st = {"scheduler": {"started": now - 2 * 86400}, "jobs": {"emails": {"result": "ok"}},
          "alerts": {"daily": "2026-12-09"}}
    r.owner_checks(now, st, settings, send)
    assert sent == []                                  # 4 quiet hours, runs ok, no pause: pacing itself
    st["jobs"]["emails"]["result"] = "failed: no internet connection - again at 15:10"
    r.owner_checks(now, st, settings, send)
    assert [s for s, _ in sent] == ["Gmail account 1 (acc1@gmail.com) has stopped sending"]   # a failure: at 3 hours
    sent.clear()
    (tmp_path / "b").mkdir()
    r2, settings2, sent2, send2 = owner_setup(tmp_path / "b", monkeypatch, [now - 26 * 3600])   # 10 sending hours
    r2.owner_checks(now, {"scheduler": {"started": now - 2 * 86400}, "jobs": {"emails": {"result": "ok"}},
                          "alerts": {"daily": "2026-12-09"}}, settings2, send2)
    assert [s for s, _ in sent2] == ["Gmail account 1 (acc1@gmail.com) has stopped sending"]  # ok but 10 hours: tell


def test_the_report_shows_gmail_blocks_apart_and_the_7_day_reply_rate_against_5_percent(tmp_path, monkeypatch):
    now = at(IST, 2026, 12, 12, 8, 5)
    r, settings, sent, send = owner_setup(tmp_path, monkeypatch, [now - 600])
    from leadgen.outreach.store import OutreachStore

    one = OutreachStore(str(tmp_path / "data" / "outreach-in.sqlite"))
    rows = [("sent", 1, None, 2 * 86400)] * 39 + [("bounced", 1, "bounce: address not found", 3600),
                                                  ("bounced", 1, "bounce: blocked as spam/policy (5.7.x)", 3600),
                                                  ("blocked", 1, "550 5.7.1 rejected", 3600)]
    for k, (status, step, err, ago) in enumerate(rows):
        one.conn.execute("INSERT INTO sends(email,lead_key,step,sent_at,day,status,error) VALUES(?,?,?,?,'d',?,?)",
                         (f"x{k}@y.in", f"k{k}", step, now - ago, status, err))
    one.conn.execute("INSERT INTO replies(email,lead_key,kind,received_at) VALUES('a@b.in','k','other',?)", (now - 86400,))
    one.conn.commit()
    r.owner_checks(now, {"scheduler": {"started": now - 86400}, "jobs": {}, "alerts": {}}, settings, send)
    body = sent[0][1]
    assert "Bounced:             2   (address not found: 1)" in body
    assert "Blocked by Gmail:    2" in body
    assert "Reply rate, last 7 days: 2.5% (1 replies from 40 businesses e-mailed) - benchmark 5%, aim 10%  BELOW 5%" in body
