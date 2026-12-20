"""Run the lead search, the e-mail hunt and the outreach on your own computer (free, and within GitHub's terms).

    python scripts/local_run.py check                 are the keys in .env right? (Google Sheet, Gmail)
    python scripts/local_run.py leads                 the next 3 cities, about an hour each, then their e-mail hunt
    python scripts/local_run.py leads --cities kolkata,mumbai --minutes 60 --hunt-minutes 30
    python scripts/local_run.py emails                today's e-mails, replies and follow-ups (office hours only)
    python scripts/local_run.py emails --dry-run      only prepares them, in the Sheet's "Email Preview" tab
    python scripts/local_run.py emails --max 1 --copy-to me@example.com   one e-mail, and a blind copy to you
    python scripts/local_run.py emails --check        only reads replies and bounces (any time of day)
    python scripts/local_run.py import                lead lists (leads-<city>.zip/.csv) and your PDF from Downloads
    python scripts/local_run.py hunt --minutes 60     more e-mail hunting in the cities searched before
    python scripts/local_run.py whatsapp list         the WhatsApp Queue (on the tablet:  whatsapp  sends them one by one)

Your keys live in settings.txt in the main folder (the first run makes it from settings-example.txt); the Google
key file (.json) goes into the secrets folder and is found by itself. Each city's memory is a file in data/.
MARKET=in (the default) works on Indian cities, MARKET=us on US cities (leadgen/market.py).
Nothing here needs GitHub: GitHub only stores the code. (docs/LOCAL.md explains it all.)
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import tomllib

try:
    import fcntl                       # Linux, Mac, Android; on Windows two runs at once are simply not prevented
except ImportError:
    fcntl = None

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
sys.path.insert(0, str(ROOT))
from leadgen import market as markets  # noqa: E402 - India or the US (settings.txt MARKET), leadgen/market.py

BUSY = 3                               # exit code: another job (the robot, or one typed by hand) is running
INDIA = ZoneInfo("Asia/Kolkata")
TITLES = {"leads": "lead search", "hunt": "e-mail hunt", "emails": "e-mail sending", "import": "import"}
KEYS = ("RQ_SHEET_ID", "GOOGLE_SERVICE_ACCOUNT_FILE", "OUTREACH_GMAIL_ADDRESS", "OUTREACH_GMAIL_APP_PASSWORD",
        "OUTREACH_SENDER_PHONE", "OUTREACH_POSTAL_ADDRESS")      # the postal address: US e-mails only (CAN-SPAM)


def key_email(path: Path) -> str:
    """The account a Google service-account key file belongs to (empty for any other file)."""
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return ""
    if isinstance(data, dict) and data.get("type") == "service_account":
        return str(data.get("client_email") or "")
    return ""


def key_files() -> list[Path]:
    """The Google service-account key files (.json, any name) in the secrets folder and the main folder."""
    return [p for folder in (ROOT / "secrets", ROOT) for p in sorted(folder.glob("*.json")) if key_email(p)]


def opens_sheet(key: Path, sheet_id: str) -> bool:
    """Whether this key may open the Sheet (one small request to Google)."""
    try:
        from google.auth.transport.requests import AuthorizedSession
        from google.oauth2 import service_account

        creds = service_account.Credentials.from_service_account_file(
            str(key), scopes=["https://www.googleapis.com/auth/spreadsheets"])
        r = AuthorizedSession(creds).get(f"https://sheets.googleapis.com/v4/spreadsheets/{sheet_id}",
                                         params={"fields": "spreadsheetId"}, timeout=30)
        return r.status_code == 200
    except Exception:  # noqa: BLE001 - no internet, a damaged key: not this one
        return False


def find_key_file() -> str:
    """The Google service-account key: the file named in the settings, else the key file in the secrets folder or
    the main folder (any name). With several (say, the key of another business too), the one that may open the
    Sheet."""
    named = os.environ.get("GOOGLE_SERVICE_ACCOUNT_FILE", "")
    if named:
        p = Path(named) if Path(named).is_absolute() else ROOT / named
        if p.is_file():
            return str(p)
    keys = key_files()
    sheet = os.environ.get("RQ_SHEET_ID", "")
    if len(keys) > 1 and sheet:
        for key in keys:
            if opens_sheet(key, sheet):
                return str(key)
    return str(keys[0]) if keys else ""


def load_env(*paths: Path) -> list[str]:
    """KEY=VALUE lines of the settings files into the environment (values already set win; the first file wins over
    later ones). Returns the settings still missing."""
    for path in paths:
        if not path.exists():
            continue
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            if value:
                os.environ.setdefault(key.strip(), value)
    key_file = find_key_file()
    if key_file:
        os.environ["GOOGLE_SERVICE_ACCOUNT_FILE"] = key_file
    else:
        os.environ.pop("GOOGLE_SERVICE_ACCOUNT_FILE", None)
    os.environ.setdefault("PYTHONUTF8", "1")              # business names in any script, also on Windows
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    needed = [k for k in KEYS if k != "OUTREACH_POSTAL_ADDRESS" or market().code == "us"]
    return [k for k in needed if not os.environ.get(k)]


def market() -> markets.Market:
    return markets.current()


def conf(name: str) -> str:
    """A campaign file of the market: conf("kolkata") -> "config/in/kolkata.toml"."""
    return f"config/{market().code}/{name}.toml"


def _fleet_file() -> dict:
    return tomllib.loads((ROOT / conf("fleet")).read_text(encoding="utf-8"))


def fleet() -> list[str]:
    return list(_fleet_file()["cities"])


def next_cities(n: int, cities: list[str] | None = None, done_elsewhere: list[str] | None = None) -> list[str]:
    """A city whose campaign is under way first (it runs every day until it is finished, e.g. Bengaluru's 7 days),
    then cities never searched (in the fleet's order; those already searched on GitHub after the others), then the
    city searched longest ago on this computer."""
    from leadgen.progress import city_progress

    cities = cities or fleet()
    elsewhere = set(_fleet_file().get("searched_on_github", []) if done_elsewhere is None else done_elsewhere)
    today = datetime.now(market().tz).date()

    def rank(c: str) -> tuple:
        db = DATA / f"{c}.sqlite"
        if not db.exists():
            return (1, -1.0 if c in elsewhere else -2.0)
        state = city_progress(db, today)
        return (0 if state and state["unfinished"] else 2, db.stat().st_mtime)
    order = {c: i for i, c in enumerate(cities)}
    return sorted(cities, key=lambda c: (*rank(c), order[c]))[:n]


def working_hours(now: datetime | None = None) -> tuple[bool, str]:
    """The businesses' office hours in the market, for WhatsApp (US: Chicago 08:30-16:30 Mon-Fri; India: 7 AM -
    9 PM every day)."""
    return market().is_working_time(now)


def email_time(now: datetime | None = None) -> tuple[bool, str]:
    """When e-mails may go out (India: 7 AM - 8 PM, mostly 9-5, Monday to Saturday, by the sending plan; US: office hours)."""
    return market().is_email_time(now)


def leadgen(*args: str) -> int:
    cmd = [sys.executable, "-m", "leadgen", *args]
    print("\n>>> " + " ".join(cmd[2:]), flush=True)
    return subprocess.call(cmd, cwd=ROOT, env=os.environ.copy())


def cmd_check(_a) -> int:
    keys = key_files()
    if len(keys) > 1:                           # which one is used, so a wrong key is easy to spot
        used = os.environ.get("GOOGLE_SERVICE_ACCOUNT_FILE", "")
        print("Google keys in the secrets folder:")
        for key in keys:
            print(f"  {key.name} ({key_email(key)})" + ("  <- used" if str(key) == used else ""))
    print(f"Market: {market().name} (MARKET in settings.txt)")
    code = leadgen("doctor", "--config", conf(fleet()[0]), "--db", str(DATA / "check.sqlite"), "--require-sheet",
                   "--sheet-test")
    accounts = gmail_accounts() or [(os.environ.get("OUTREACH_GMAIL_ADDRESS", ""), "")]
    code2 = 0
    for i, (addr, pw) in enumerate(accounts, start=1):
        print(f"\nGmail{f' account {i} ({addr})' if len(accounts) > 1 else ''}: preparing one e-mail (nothing is sent) "
              "to test the login...")
        if pw:
            os.environ.update(OUTREACH_GMAIL_ADDRESS=addr, OUTREACH_GMAIL_APP_PASSWORD=pw)
        code2 = max(code2, leadgen("outreach", "--config", conf("outreach"), "--db", str(account_db(i)),
                                   "--mode", "dry-run", "--max-emails", "1", *account_args(i, len(accounts))))
    if accounts and accounts[0][1]:
        os.environ.update(OUTREACH_GMAIL_ADDRESS=accounts[0][0], OUTREACH_GMAIL_APP_PASSWORD=accounts[0][1])
    return code or code2


def cmd_leads(a) -> int:
    known = fleet()
    wanted = [c.strip() for c in a.cities.split(",") if c.strip()] if a.cities else next_cities(a.count, known)
    unknown = [c for c in wanted if c not in known]
    if unknown:
        print(f"Unknown cities: {', '.join(unknown)}. Choose from: {', '.join(known)}")
        return 2
    print(f"Cities this time: {', '.join(wanted)} ({a.minutes:.0f} min search + {a.hunt_minutes:.0f} min e-mail hunt each)")
    worst = 0
    for city in wanted:
        common = ["--config", conf(city), "--db", str(DATA / f"{city}.sqlite")]
        worst = max(worst, leadgen("run", *common, "--budget-minutes", str(a.minutes)))
        if a.hunt_minutes > 0:
            worst = max(worst, leadgen("email-hunt", *common, "--limit", "1500", "--budget-minutes", str(a.hunt_minutes)))
    tab = "India Leads" if market().code == "in" else "Leads"
    print(f"\nDone. The new leads are in your Google Sheet ({tab} tab); each city's memory is in the data folder.")
    return worst


class Busy(Exception):
    pass


@contextmanager
def job_lock(what: str, wait: bool = False):
    """One lead search / e-mail run / import at a time (the robot and commands typed by hand share this lock).
    wait: wait until the job holding it has finished (the import), instead of giving up with Busy."""
    DATA.mkdir(exist_ok=True)
    fh = open(DATA / "robot.lock", "a+")
    if fcntl is not None:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            fh.seek(0)
            holder = fh.read().strip() or "another job"
            if not wait:
                fh.close()
                raise Busy(holder)
            print(f"Waiting: {holder} is running. The {TITLES.get(what, what)} starts by itself when it has "
                  "finished - leave Termux open (Ctrl+C cancels).", flush=True)
            try:
                fcntl.flock(fh, fcntl.LOCK_EX)
            except BaseException:
                fh.close()
                raise
    fh.seek(0)
    fh.truncate()
    who = "the robot" if os.environ.get("ROBOT_JOB") else "typed by hand"
    fh.write(f"{TITLES.get(what, what)} ({who}, since {datetime.now(INDIA):%H:%M} India time)")
    fh.flush()
    try:
        yield
    finally:
        fh.seek(0)
        fh.truncate()
        fh.close()                     # also releases the lock


def not_yet_hunted(db: Path) -> int:
    """Businesses of a city with no e-mail yet that the e-mail hunt has not looked at."""
    sys.path.insert(0, str(ROOT))
    from leadgen.hunt import HUNT_VERSION, LEADS

    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        return con.execute(f"SELECT COUNT(*) FROM places WHERE {LEADS} AND key NOT IN (SELECT place_key FROM contacts "
                           "WHERE kind='email' AND confidence!='low') AND key NOT IN (SELECT place_key FROM tasks "
                           "WHERE kind='hunt' AND key LIKE ?)", (f"hunt:{HUNT_VERSION}:%",)).fetchone()[0]
    except sqlite3.Error:
        return 0
    finally:
        con.close()


def cmd_hunt(a) -> int:
    """More e-mail hunting in cities searched before: the city with the most businesses still to look at first."""
    known = set(fleet())
    todo = sorted(((not_yet_hunted(db), db.stem) for db in DATA.glob("*.sqlite") if db.stem in known), reverse=True)
    todo = [(n, city) for n, city in todo if n]
    if not todo:
        print("Every business found so far has been looked at by the e-mail hunt.")
        return 0
    end = time.time() + a.minutes * 60
    worst = 0
    for n, city in todo:
        left = (end - time.time()) / 60
        if left < 5:
            break
        minutes = min(left, max(15.0, a.minutes / 2))
        print(f"\n{city}: {n} businesses without an e-mail not looked at yet ({minutes:.0f} min)")
        worst = max(worst, leadgen("email-hunt", "--config", conf(city), "--db", str(DATA / f"{city}.sqlite"),
                                   "--limit", "1500", "--budget-minutes", f"{minutes:.0f}"))
    return worst


def pdf_edition(path: Path) -> str:
    """The edition stamped in a PDF's title by marketing/build_pitch.py ("IN-2026-10-11"); "" if none."""
    try:
        data = path.read_bytes()
    except OSError:
        return ""
    found = re.search(rb"/Title\s*\([^)]*?edition ([A-Za-z0-9.-]+)\)", data)
    return found.group(1).decode("ascii") if found else ""


def series(edition: str) -> str:
    """ "INT" for the Aurenflow brochure all four robots send (INT-2026-12e), "IN" for AR's own India PDF."""
    return (edition or "").split("-", 1)[0]


def attachment() -> Path:
    """The PDF for first e-mails (and the WhatsApp chats): your own copy (with your number), once `import` took it
    from Downloads, but only if it is the same edition as the PDF in the code; an outdated copy is never sent - the
    newest one from the code goes out until you import your copy of it."""
    m = market()
    own, public = DATA / f"attachment{m.pdf_suffix}.pdf", ROOT / "marketing" / f"pitch{m.pdf_suffix}.pdf"
    if own.is_file() and public.is_file():
        mine, newest = pdf_edition(own), pdf_edition(public)
        if series(mine) and series(mine) != series(newest):
            return own          # the shared Aurenflow brochure (owner, 20 Dec 2026): not an older India PDF
        if mine != newest:
            return public
        return own if mine or own.stat().st_mtime >= public.stat().st_mtime else public
    return own if own.is_file() else public


def attachments() -> list[Path]:
    """The PDFs on every first e-mail: since 28 November 2026 just one, attachment() (India: the customer-growth
    brochure from marketing/build_brochure.py, your own copy once imported). WhatsApp chats get the same one."""
    return [attachment()]


def pdf_paused(addr: str, now: datetime | None = None) -> bool:
    """This Gmail account sends its first e-mails without the PDF for now ([outreach.email] pdf_off_accounts until
    pdf_off_until; the owner, 2 December 2026, while das.ravik002 regains its standing with Gmail)."""
    try:
        from leadgen.config import load_config

        e = load_config(conf("outreach"))["outreach"]["email"]
        until = datetime.fromisoformat(str(e.get("pdf_off_until") or ""))
    except (ValueError, KeyError, OSError):
        return False
    accounts = {str(x).strip().lower() for x in e.get("pdf_off_accounts") or []}
    return (addr or "").strip().lower() in accounts and (now or datetime.now(until.tzinfo)) < until


ACCOUNT_SUFFIXES = ("",) + tuple(f"_{i}" for i in range(2, 11))     # up to 10 Gmail accounts (17 Dec 2026)


def gmail_accounts() -> list[tuple[str, str]]:
    """The Gmail accounts that send: OUTREACH_GMAIL_ADDRESS / OUTREACH_GMAIL_APP_PASSWORD in settings.txt, then the
    same with _2 ... _10 at the end for more accounts (each one sends its own share; docs/LOCAL.md)."""
    out = []
    for suffix in ACCOUNT_SUFFIXES:
        addr = os.environ.get(f"OUTREACH_GMAIL_ADDRESS{suffix}", "").strip()
        pw = os.environ.get(f"OUTREACH_GMAIL_APP_PASSWORD{suffix}", "").strip()
        if addr and pw:
            out.append((addr, pw))
    return out


def account_db(i: int) -> Path:
    """The e-mail memory of Gmail account i (1: data/outreach-in.sqlite, 2: data/outreach-in-2.sqlite, ...)."""
    base = DATA / market().outreach_db
    return base if i == 1 else base.with_name(f"{base.stem}-{i}{base.suffix}")


def account_args(i: int, n: int) -> list[str]:
    """What account i of n does besides sending: its share of the businesses (split by e-mail domain), a look into
    the other accounts' memory before each new business (never e-mailed twice), its own tabs; WhatsApp is account 1's."""
    if n <= 1:
        return []
    others = [x for j in range(1, n + 1) if j != i for x in ("--also-db", str(account_db(j)))]
    return ["--lane", f"{i}/{n}", *others] + (["--no-whatsapp", "--tab-suffix", f" {i}"] if i > 1 else [])


def run_accounts(lanes: list[tuple[int, str, list[str], dict]]) -> int:
    """Run the e-mail runs of several Gmail accounts at the same time (each sends its own share), then show what each
    did. One account: as before, its output straight on the screen."""
    if len(lanes) == 1:
        _, _, args, env = lanes[0]
        saved = {k: os.environ.get(k) for k in env}
        os.environ.update(env)
        try:
            return leadgen(*args)
        finally:                       # this account's settings only for its run
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
    procs = []
    for i, addr, args, env in lanes:
        log = DATA / f"emails-account-{i}.log"
        fh = open(log, "w", encoding="utf-8")
        print(f">>> Gmail account {i} ({addr}): " + " ".join(args), flush=True)
        procs.append((i, addr, log, fh, subprocess.Popen([sys.executable, "-m", "leadgen", *args], cwd=ROOT,
                                                         env={**os.environ, **env}, stdout=fh, stderr=subprocess.STDOUT)))
    worst = 0
    for i, addr, log, fh, proc in procs:
        worst = max(worst, proc.wait())
        fh.close()
        print(f"\n=== Gmail account {i} ({addr}) ===")
        print(log.read_text(encoding="utf-8", errors="replace").rstrip())
    return worst


def resume_sending(now: float | None = None) -> list[str]:
    """emails --resume: end a sending pause of every Gmail account now (it then gets a fresh start: the bounce brake
    judges only the e-mails sent from now on). One line per account that was paused."""
    from leadgen.outreach.store import OutreachStore
    from leadgen.util import fmt_local

    now = time.time() if now is None else now
    out = []
    for i in range(1, 4):
        db = account_db(i)
        if not db.is_file():
            continue
        store = OutreachStore(str(db))
        try:
            until = float(store.get("paused_until", 0) or 0)
            if until <= now:
                continue
            why = str(store.get("pause_reason", "") or "")
            store.set("paused_until", 0)
            store.set("bounce_window_from", now)
            out.append(f"Gmail account {i}: the pause until {fmt_local(market().tz.key, until)} ({why}) is ended")
        finally:
            store.conn.close()
    return out


def email_test(a) -> int:
    """emails --test-to ADDRESS ...: the next first e-mail, exactly as a business would get it (words, subject, PDF),
    from each Gmail account to your own test addresses only; then you look where it landed."""
    accounts = gmail_accounts() or [(os.environ.get("OUTREACH_GMAIL_ADDRESS", ""), "")]
    n, only = len(accounts), getattr(a, "account", 0) or 0
    lanes = []
    for i, (addr, pw) in enumerate(accounts, start=1):
        if only and i != only:
            continue
        args = ["outreach", "--config", conf("outreach"), "--db", str(account_db(i)), "--mode", "live",
                *account_args(i, n), "--test-to", *a.test_to]
        if not a.no_pdf and not pdf_paused(addr):
            args += [x for pdf in attachments() for x in ("--attach", str(pdf))]
        env = {"OUTREACH_GMAIL_ADDRESS": addr, "OUTREACH_GMAIL_APP_PASSWORD": pw} if pw else {}
        lanes.append((i, addr, args, env))
    code = run_accounts(lanes)
    print("\nNow open each test mailbox (in the Gmail app: Primary, Promotions, Updates AND Spam) and note where the "
          "e-mail from each of your accounts landed. Send me a screenshot.")
    return code


def cmd_emails(a) -> int:
    m = market()
    if getattr(a, "resume", False):
        lines = resume_sending()
        print("\n".join(lines) if lines else "No Gmail account is paused: nothing to do.")
        if lines:
            print("The robot sends again at its next hourly e-mail time (robot status shows it).")
        return 0
    if getattr(a, "test_to", None):
        return email_test(a)
    ok, when = email_time()
    if not ok and not a.now and not a.check:
        print(f"It is {when}: outside office hours in {m.name}.\n"
              f"E-mails that arrive at night look like spam. Run this again then ({m.email_india_time or m.india_time}),\n"
              "or add --now to send anyway.")
        return 0
    accounts = gmail_accounts() or [(os.environ.get("OUTREACH_GMAIL_ADDRESS", ""), "")]
    n, only = len(accounts), getattr(a, "account", 0) or 0
    if only and not 1 <= only <= n:
        print(f"There is no Gmail account {only}: settings.txt has {n}.")
        return 2
    lanes = []
    for i, (addr, pw) in enumerate(accounts, start=1):
        if only and i != only:
            continue
        # Without --max, each run sends what the sending plan (or today's limit) allows now, a minute or two apart:
        # the robot runs this every hour.
        args = ["outreach", "--config", conf("outreach"), "--db", str(account_db(i)),
                "--mode", "dry-run" if a.dry_run else "live", *account_args(i, n)]
        if a.check:
            args += ["--max-emails", "0"]
        elif a.max is not None:
            args += ["--max-emails", str(a.max)]
        if not a.no_pdf and not pdf_paused(addr):
            args += [x for pdf in attachments() for x in ("--attach", str(pdf))]
        if a.copy_to:
            args += ["--bcc", a.copy_to]
        sent = DATA / ("last-sent.csv" if i == 1 else f"last-sent-{i}.csv")
        sent.unlink(missing_ok=True)
        env = {"OUTREACH_SENT_CSV": str(sent)}
        if pw:
            env.update(OUTREACH_GMAIL_ADDRESS=addr, OUTREACH_GMAIL_APP_PASSWORD=pw)
        if i > 1 and not os.environ.get("OUTREACH_NOTIFY_EMAIL"):
            env["OUTREACH_NOTIFY_EMAIL"] = accounts[0][0]      # replies to every account: alerts to the first one
        lanes.append((i, addr, args, env))
    code = run_accounts(lanes)
    for i, addr, _, env in lanes:
        sent = Path(env["OUTREACH_SENT_CSV"])
        if not sent.is_file():
            continue
        with sent.open(encoding="utf-8") as fh:
            rows = list(csv.DictReader(fh))
        print(f"\nE-mails sent this run ({len(rows)})" + (f" from {addr}" if len(lanes) > 1 else "") + ":")
        for r in rows:
            print(f"  {r['Lead ID']}  {r['Business']}  ->  {r['To']}  [{r['Result']}]  \"{r['Subject']}\"")
        if a.copy_to and any(r["Result"] == "sent" for r in rows):
            # Gmail accepted it for both; whether it delivers is up to Gmail - the copy is the proof
            print(f"Gmail also took a blind copy of each for {a.copy_to}: it should be there within minutes "
                  "(Inbox or Spam). If not, docs/LOCAL.md, \"A test e-mail first\", says what to check.")
    return code


def download_folders() -> list[Path]:
    """Where a browser saves downloads: the tablet's Download folder (also inside Ubuntu), else ~/Downloads."""
    names = [os.environ.get("DOWNLOAD_DIR", ""), "/sdcard/Download", "/storage/emulated/0/Download",
             str(Path.home() / "Downloads")]
    out: list[Path] = []
    for n in names:
        p = Path(n) if n else None
        if p and p.is_dir() and not any(p.samefile(q) for q in out):
            out.append(p)
    return out


REPLY_KINDS = {"positive": "interested", "other": "in the middle", "negative": "not interested"}


def report_data(days: int = 14, now: datetime | None = None) -> dict:
    """What the e-mails did, from every Gmail account's memory (read only): per day the e-mails sent (first and
    follow-up), bounced and delivered, and the replies by kind; and every reply with who sent it. Opens are not
    counted: the e-mails carry no tracking pixel (it would send them to spam), so nothing tells us."""
    tz = market().tz
    now = now or datetime.now(tz)
    addrs = [a for a, _ in gmail_accounts()] or [os.environ.get("OUTREACH_GMAIL_ADDRESS", "")]
    from leadgen.outreach.classify import looks_automatic

    per_day: dict[str, dict] = {}
    replies: list[dict] = []
    automatic = 0
    blank = lambda: {"first": 0, "followup": 0, "bounced": 0, "positive": 0, "other": 0, "negative": 0}  # noqa: E731
    for i in range(1, 4):
        db = account_db(i)
        if not db.is_file():
            continue
        account = addrs[i - 1] if i - 1 < len(addrs) and addrs[i - 1] else f"Gmail account {i}"
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        try:
            for day, step, status in con.execute("SELECT day, step, status FROM sends"):
                d = per_day.setdefault(day, blank())
                if status in ("sent", "invalid"):
                    d["first" if step <= 1 else "followup"] += 1
                if status in ("invalid", "bounced"):
                    d["bounced"] += 1
            names = {e: (b or "", lid or "") for e, b, lid in con.execute("SELECT email, business, lead_id FROM threads")}
            for email, kind, at, text, uid in con.execute("SELECT email, kind, received_at, snippet, imap_uid FROM "
                                                          "replies ORDER BY received_at"):
                if kind not in REPLY_KINDS:
                    continue
                if looks_automatic(str(text or "")):      # a receipt, ticket or survey stored as a reply before
                    automatic += 1                       # 8 November 2026: not a person, left out
                    continue
                day = datetime.fromtimestamp(at, tz).date().isoformat()
                per_day.setdefault(day, blank())[kind] += 1
                business, lead_id = names.get(email, ("", ""))
                replies.append({"date": datetime.fromtimestamp(at, tz).strftime("%Y-%m-%d %H:%M"), "kind": kind,
                                "their_email": email or "", "business": business, "lead_id": lead_id,
                                "our_account": account, "reply": " ".join(str(text or "").split()),
                                "account": i, "at": float(at), "uid": int(uid or 0)})
        except sqlite3.Error:
            pass
        finally:
            con.close()
    first_day = (now.date() - timedelta(days=max(1, days) - 1)).isoformat()
    shown = {d: v for d, v in sorted(per_day.items()) if d >= first_day}
    total = blank()
    for v in per_day.values():
        for k in total:
            total[k] += v[k]
    return {"days": shown, "total": total, "replies": replies, "automatic": automatic}


def latest_replies(replies: list[dict]) -> list[dict]:
    """One entry per person and Gmail account: their latest reply (its kind counts)."""
    last: dict[tuple, dict] = {}
    for x in replies:
        last[(x["their_email"], x["account"])] = x
    return sorted(last.values(), key=lambda x: x["at"])


def reply_status(people: list[dict], offline: bool = False) -> bool:
    """Look in each Gmail account (read-only) whether you answered each reply and opened it: sets "answered" and
    "seen" on each entry. False when Gmail could not be checked (then nothing is marked answered)."""
    if offline or not people:
        return not people
    from leadgen.outreach.inbox import GmailInbox

    accounts = gmail_accounts() or [(os.environ.get("OUTREACH_GMAIL_ADDRESS", ""),
                                     os.environ.get("OUTREACH_GMAIL_APP_PASSWORD", ""))]
    ok = True
    for i, (addr, pw) in enumerate(accounts, start=1):
        mine = [x for x in people if x["account"] == i]
        if not mine:
            continue
        if not (addr and pw):
            ok = False
            continue
        try:
            status = GmailInbox(addr, pw).answered([(x["their_email"], x["uid"], x["at"]) for x in mine])
        except Exception as exc:  # noqa: BLE001 - no internet, login refused: the report still shows the rest
            print(f"(Could not check {addr}: {type(exc).__name__}: {exc})")
            ok = False
            continue
        for x in mine:
            x.update(status.get(x["their_email"], {}))
    return ok


def cmd_report(a) -> int:
    r = report_data(a.days)
    line = lambda c: "  ".join(f"{x:>{w}}" if j else f"{x:<{w}}" for j, (x, w) in enumerate(zip(c, WIDTHS)))  # noqa: E731
    head = ["Date", "Sent", "First", "Follow-up", "Bounced", "Delivered", "Replies", "Interested", "Middle", "No"]

    def row(label: str, v: dict) -> list:
        sent = v["first"] + v["followup"]
        return [label, sent, v["first"], v["followup"], v["bounced"], max(0, sent - v["bounced"]),
                v["positive"] + v["other"] + v["negative"], v["positive"], v["other"], v["negative"]]
    print(f"E-mails per day, all Gmail accounts together (last {a.days} days; opens cannot be counted - the e-mails "
          "carry no tracking pixel):\n")
    print(line(head))
    for day, v in r["days"].items():
        print(line(row(day, v)))
    print(line(row("All days", r["total"])))
    people = latest_replies(r["replies"])                 # one line per person: their last reply
    checked = reply_status(people, offline=a.offline)
    waiting = [x for x in people if not x.get("answered")]
    done = len(people) - len(waiting)
    print(f"\nReplies from real people since day one: {len(people)} - {done} answered by you, {len(waiting)} still "
          "waiting for your answer" + ("" if checked else " (Gmail not checked: shown as not answered)") + "."
          + (f" Left out: {r['automatic']} automatic replies (receipts, tickets, surveys)." if r["automatic"] else ""))
    for kind in ("positive", "other", "negative"):
        items = [x for x in waiting if x["kind"] == kind]
        print(f"\nNot answered yet - {REPLY_KINDS[kind]} ({len(items)}):" + ("" if items else " none"))
        for x in reversed(items):
            seen = {True: "opened", False: "NOT OPENED", None: ""}[x.get("seen")]
            print(f"  {x['their_email']}   {x['business']} {x['lead_id']}".rstrip()
                  + f"   {x['date']}, to {x['our_account']}" + (f", {seen}" if seen else ""))
            print(f"      \"{x['reply'][:160]}\"" if x["reply"] else
                  "      (no text: maybe a picture or an attachment - open it in Gmail)")
    if a.all and done:
        print(f"\nAlready answered ({done}):")
        for x in people:
            if x.get("answered"):
                print(f"  {x['their_email']}   {x['business']}   {REPLY_KINDS[x['kind']]}, {x['date']}")
    folders = download_folders()
    if folders and r["replies"]:
        out = folders[0] / "aurenflow-replies.csv"
        with out.open("w", newline="", encoding="utf-8") as fh:
            cols = ["date", "kind", "their_email", "business", "lead_id", "our_account", "answered", "opened", "reply"]
            w = csv.DictWriter(fh, cols, extrasaction="ignore")
            w.writeheader()
            yes = {True: "yes", False: "no", None: "?"}
            for x in people:
                w.writerow({**x, "kind": REPLY_KINDS[x["kind"]], "answered": yes[x.get("answered")],
                            "opened": yes[x.get("seen")]})
        print(f"\nAll replies are also in {out} (opens in Google Sheets; add your own notes there).")
    print("\nTo answer them: the India Replies tab in your Sheet has every reply with its next step; reply from the "
          "Gmail account shown after \"to\".")
    return 0


WIDTHS = (10, 5, 5, 9, 7, 9, 7, 10, 6, 3)


def cmd_import(a) -> int:
    folders = [Path(f) for f in a.folder] if a.folder else download_folders()
    found = lambda pattern: sorted({f for d in folders for f in d.glob(pattern) if f.is_file()},  # noqa: E731
                                   key=lambda f: f.stat().st_mtime)
    m = market()
    # The newest edition wins, then the newest file (an old copy left in Downloads is never taken by mistake).
    pdfs = sorted({f for pattern in m.own_pdfs for f in found(pattern)}, key=lambda f: (pdf_edition(f), f.stat().st_mtime))
    if pdfs:                           # needs no lock: an e-mail run going on now reads the old or the new file whole
        own = DATA / f"attachment{m.pdf_suffix}.pdf"
        public = ROOT / "marketing" / f"pitch{m.pdf_suffix}.pdf"
        mine, newest = pdf_edition(pdfs[-1]), pdf_edition(public)
        if public.is_file() and mine != newest and series(mine) == series(newest):
            print(f"Your PDF {pdfs[-1].name} is an older edition ({mine or 'no edition'}; the newest is {newest}), so "
                  "it is NOT used. E-mails and WhatsApp carry the newest PDF from the code until you save the new copy "
                  "of yours into Download and type  import  again.")
        else:
            tmp = own.with_name(own.name + ".new")
            shutil.copyfile(pdfs[-1], tmp)
            os.replace(tmp, own)
            print(f"Your PDF {pdfs[-1].name} (edition {mine or '-'}) is attached to first e-mails to {m.name} and sent "
                  "in WhatsApp chats from now on.")
    lists = [str(f) for f in found("leads-*.zip") + found("leads-*.csv")]
    if m.code == "in":
        # India finds its own leads (the robot's lead search every night); leads-<city>.zip files are the US
        # searches' lists from GitHub. Importing them waited for the robot's e-mail run (up to an hour, 1 December
        # 2026) only to put US businesses in the Sheet: never for India.
        if lists:
            print("Lead lists " + ", ".join(Path(f).name for f in lists) + " are the US searches' lists: not for "
                  "India (its robot finds its own leads every night), so they are left alone.")
        if not pdfs:
            print(f"No PDF of yours ({', '.join(m.own_pdfs)}) in " + ", ".join(map(str, folders)) + ".")
        return 0 if pdfs else 1
    if not lists:
        print("No lead list (leads-<city>.zip or .csv) in " + ", ".join(map(str, folders)) + ". Download it first "
              "(docs/LOCAL.md, \"Lead lists from GitHub\").")
        return 0 if pdfs else 1
    print("Lead lists: " + ", ".join(Path(f).name for f in lists))
    # Lead lists come from the US searches on GitHub (docs/LOCAL.md); any US city file knows their Sheet tabs.
    with job_lock("import", wait=True):  # the Sheet gets one writer at a time: after the robot's job, if one runs
        return leadgen("import-leads", "--config", "config/us/austin.toml", *lists,
                       *(["--dry-run"] if a.dry_run else []))


TEMPORARY = 5                          # whatsapp: the Sheet or the internet did not answer - try again later


def phone_e164(raw: str) -> str:
    """A phone number typed by hand ("987-654-3210") in international form ("+919876543210"); "" if it is not one.
    Without a country code it is taken as a number of the market's country."""
    import phonenumbers

    try:
        num = phonenumbers.parse(raw, "IN" if market().code == "in" else "US")
    except phonenumbers.NumberParseException:
        return ""
    return phonenumbers.format_number(num, phonenumbers.PhoneNumberFormat.E164) if phonenumbers.is_valid_number(num) else ""


def cmd_whatsapp(a) -> int:
    """The WhatsApp Queue from the tablet (android/whatsapp.sh): list, the next message, a result, a test message.
    Sends nothing. The Sheet or the internet not answering is no crash: exit code 5, and the tablet tries again."""
    try:
        return _whatsapp(a)
    except Exception as exc:  # noqa: BLE001 - the tablet's loop must go on; nothing is lost (it keeps the result)
        print(f"The Google Sheet did not answer ({type(exc).__name__}: {str(exc)[:150]}). Nothing is lost - "
              "try again in a minute.")
        return TEMPORARY


def _whatsapp(a) -> int:
    if a.action == "pdf":
        # The PDF the tablet sends into each chat after the message: the same one the e-mails carry (your own copy
        # once  import  took it), as "<path from the main folder>\t<the name the business sees>".
        pdf = attachment()
        brand = "Aurenflow"
        try:
            sys.path.insert(0, str(ROOT))
            from leadgen.config import load_config

            brand = load_config(str(ROOT / conf("outreach")))["outreach"]["sender"].get("business") or brand
        except Exception:  # noqa: BLE001 - the name only
            pass
        if not pdf.is_file():
            print("No PDF found (marketing/pitch-in.pdf is missing): type  update  first.")
            return 1
        print(f"{pdf.relative_to(ROOT)}\t{brand.replace(' ', '-')}-overview.pdf")
        return 0
    sys.path.insert(0, str(ROOT))
    from leadgen.config import load_config
    from leadgen.outreach import wa_queue
    from leadgen.outreach.whatsapp import REASONS, wa_link
    from leadgen.sheets import SheetsClient

    cfg = load_config(str(ROOT / conf("outreach")))
    client, tab = SheetsClient(cfg.sheet_id), cfg["outreach"]["tabs"]["whatsapp"]
    line = lambda *fields: print("\t".join(" ".join(str(f).split()) or "-" for f in fields))  # noqa: E731
    if a.action == "test":
        number = phone_e164(a.number)
        if not number:
            print(f"{a.number!r} is not a phone number. Type it with the country code (+91 98765 43210) or as "
                  "10 digits (9876543210).")
            return 2
        items = wa_queue.pending(client, tab)          # reads the Sheet: shows the tablet is connected to it
        business = cfg["outreach"]["sender"].get("business") or "Aurenflow"
        text = (f"Test message from {business}: the WhatsApp system on our tablet is running and synced with our lead "
                f"sheet ({len(items)} message{'' if len(items) == 1 else 's'} in today's queue). No need to reply.")
        print(f"Google Sheet: connected, {len(items)} message{'' if len(items) == 1 else 's'} in the {tab} tab.")
        line(0, "-", number, "-", "Test message", wa_link(number, text))
        return 0
    if a.action == "mark":
        row = wa_queue.mark(client, tab, a.row, "" if a.key == "-" else a.key, a.number, a.result)
        print(f"Saved: {a.result}" if row else "That message is no longer in the WhatsApp Queue tab - nothing saved.")
        return 0 if row else 1
    items = wa_queue.pending(client, tab, cfg["outreach"].get("offer", ""))
    # Businesses that said yes first (they are waiting for their preview), then the oldest messages: a day you did
    # not send comes before the next day's (also after the tab was sorted by hand).
    items.sort(key=lambda it: (it["why"] != REASONS["opted_in"], it["date"] or "9999"))
    if a.action == "next":
        digits = lambda n: "".join(ch for ch in str(n) if ch.isdigit())  # noqa: E731
        skip = {digits(n) for n in (a.skip or [])}
        items = [it for it in items if digits(it["number"]) not in skip]       # done this time, maybe not saved yet
        if items:
            it = items[0]
            # one line for android/whatsapp.sh: tab-separated, no field empty (bash would merge two tabs)
            line(*(it[k] for k in ("row", "key", "number", "lead_id", "business", "link")))
        return 0
    m = market()
    ok, when = working_hours()
    print(f"WhatsApp Queue: {len(items)} message{'' if len(items) == 1 else 's'} to send.")
    for it in items[:15]:
        print(f"  {it['lead_id']:<11} {it['business'][:34]:<35} {it['number']:<17} {it['why']}")
    if items and not ok and not a.now:
        print(f"\nIt is {when}: outside office hours in {m.name}. A message at night looks like spam - send them "
              f"{m.india_time} (or add --now).")
        return 4
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check", help="test the keys in .env (Google Sheet and Gmail)")
    rp = sub.add_parser("report", help="e-mails sent per day, bounces, replies (interested / middle / no) and who replied")
    rp.add_argument("--days", type=int, default=14, help="how many days to show (default 14)")
    rp.add_argument("--all", action="store_true", help="also list the replies you already answered")
    rp.add_argument("--offline", action="store_true", help="don't look in Gmail (answered / opened unknown)")
    le = sub.add_parser("leads", help="find businesses in the next cities and look for their e-mail addresses")
    le.add_argument("--count", type=int, default=3, help="how many cities this time (default 3)")
    le.add_argument("--cities", default="", help="these cities instead, e.g. kolkata,mumbai")
    le.add_argument("--minutes", type=float, default=60.0, help="search time per city (default 60)")
    le.add_argument("--hunt-minutes", type=float, default=30.0, help="e-mail hunt time per city (default 30)")
    hu = sub.add_parser("hunt", help="more e-mail hunting in cities searched before")
    hu.add_argument("--minutes", type=float, default=60.0, help="time for all cities together (default 60)")
    em = sub.add_parser("emails", help="send today's e-mails, read replies, send follow-ups")
    em.add_argument("--dry-run", action="store_true", help="only prepare the e-mails (Email Preview tab)")
    em.add_argument("--now", action="store_true", help="also outside office hours")
    em.add_argument("--max", type=int, default=None, help="this many new e-mails now (default: this hour's share)")
    em.add_argument("--attach-pdf", action="store_true", help=argparse.SUPPRESS)      # the PDF is attached anyway now
    em.add_argument("--no-pdf", action="store_true", help="first e-mails without the PDF")
    em.add_argument("--copy-to", default="", help="a blind copy of each first e-mail to this address (yours)")
    em.add_argument("--check", action="store_true", help="only read replies and bounces, send nothing (any time)")
    em.add_argument("--account", type=int, default=0, help="only this Gmail account (1, 2 or 3; default: all)")
    em.add_argument("--resume", action="store_true", help="end a sending pause now (e.g. the bounce brake's)")
    em.add_argument("--test-to", nargs="+", default=[], metavar="ADDRESS",
                    help="spam test: the next first e-mail, exactly as a business gets it, only to these addresses")
    wa = sub.add_parser("whatsapp", help="the WhatsApp Queue: what to send, the next message, a result (sends nothing)")
    wa_sub = wa.add_subparsers(dest="action", required=True)
    wl = wa_sub.add_parser("list", help="the messages waiting")
    wl.add_argument("--now", action="store_true", help="also outside office hours")
    wn = wa_sub.add_parser("next", help="the next message, as one line for the tablet")
    wn.add_argument("--skip", action="append", default=[], help="a number already dealt with this time")
    wt = wa_sub.add_parser("test", help="a test message to one number, as one line for the tablet")
    wt.add_argument("number")
    wa_sub.add_parser("pdf", help="the PDF the tablet sends after each message (path and name)")
    wm = wa_sub.add_parser("mark", help="the result of one message")
    wm.add_argument("row", type=int)
    wm.add_argument("key")
    wm.add_argument("number")
    wm.add_argument("result", choices=["Sent", "Not on WhatsApp", "Replied", "Interested", "Not interested", "Skip"])
    im = sub.add_parser("import", help="lead lists from GitHub (leads-<city>.zip) and your PDF (Aurenflow-overview.pdf) "
                                       "from Downloads")
    im.add_argument("--folder", action="append", default=[], help="look here instead of the Download folder")
    im.add_argument("--dry-run", action="store_true", help="only count what would be added to the Sheet")
    a = ap.parse_args(argv)
    DATA.mkdir(exist_ok=True)
    missing = load_env(ROOT / "settings.txt", ROOT / ".env")
    if a.cmd == "report":                          # reads this device's memory only: no keys, no lock needed
        return cmd_report(a)
    if missing:
        names = [("the Google key file (.json) in the secrets folder" if k == "GOOGLE_SERVICE_ACCOUNT_FILE" else k)
                 for k in missing]
        print("Still missing: " + ", ".join(names) + "\nFill them in settings.txt (Windows: open it with Notepad; "
              "Android: type  settings ), save, and run this again. Help: docs/LOCAL.md")
        # The lead search, the e-mail hunt and the import need only the Google Sheet; e-mails also need Gmail.
        if a.cmd in ("check", "emails") or "RQ_SHEET_ID" in missing or "GOOGLE_SERVICE_ACCOUNT_FILE" in missing:
            return 2
    run = {"check": cmd_check, "leads": cmd_leads, "hunt": cmd_hunt, "emails": cmd_emails, "import": cmd_import,
           "whatsapp": cmd_whatsapp}[a.cmd]
    if a.cmd in ("check", "whatsapp") or getattr(a, "resume", False) or getattr(a, "test_to", None):   # single cells / one setting: no need to wait
        return run(a)
    if a.cmd == "import":              # takes the lock itself, for the Sheet part only, and waits for it
        try:
            return run(a)
        except KeyboardInterrupt:
            print("\nCancelled - the lead lists were not imported (type  import  again later).")
            return 130
    try:
        with job_lock(a.cmd):
            return run(a)
    except Busy as exc:
        print(f"Busy: {exc} is running. Try again when it has finished (robot status shows it).")
        return BUSY


if __name__ == "__main__":
    sys.exit(main())
