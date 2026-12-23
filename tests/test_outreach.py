"""Outreach: e-mail sequences + WhatsApp queue against a fake Gmail (SMTP/IMAP) and a fake Google Sheet."""
from __future__ import annotations

import imaplib
import re
import smtplib
from datetime import datetime
from email.message import EmailMessage
from email.utils import make_msgid
from zoneinfo import ZoneInfo

import pytest
from conftest import make_config
from helpers import FakeSheetsSession

from leadgen.outreach.classify import classify_reply, new_text
from leadgen.outreach.engine import Outreach
from leadgen.outreach.inbox import GmailInbox
from leadgen.outreach.mailer import GmailSender, build_message, classify_smtp_error
from leadgen.outreach.store import OutreachStore
from leadgen.sheets import LEAD_COLUMNS, SheetsClient

IST = ZoneInfo("Asia/Kolkata")
SENDER = {"name": "Ravi Kumar", "business": "Green Supply Co", "phone": "+91 90000 00000", "city": "Kolkata",
          "notify_email": "owner@example.com"}


def ts(y, m, d, hh, mm=0):
    return datetime(y, m, d, hh, mm, tzinfo=IST).timestamp()


class Clock:
    def __init__(self, t):
        self.t = t
        self.slept = []

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.slept.append(s)
        self.t += s


# -- fake Gmail -------------------------------------------------------------------------------
class SmtpWorld:
    def __init__(self, fail=None, auth_ok=True):
        self.sent: list[EmailMessage] = []
        self.logins = 0
        self.fail = fail or (lambda msg: None)
        self.auth_ok = auth_ok

    def factory(self, host, port, timeout=None):
        world = self

        class Conn:
            def ehlo(self):
                pass

            def starttls(self, context=None):
                pass

            def login(self, user, pw):
                if not world.auth_ok:
                    raise smtplib.SMTPAuthenticationError(535, b"5.7.8 Username and Password not accepted")
                world.logins += 1

            def send_message(self, msg):
                exc = world.fail(msg)
                if exc:
                    raise exc
                world.sent.append(msg)
                return {}

            def quit(self):
                pass
        return Conn()

    def to(self, addr):
        return [m for m in self.sent if m["To"] == addr]


class ImapWorld:
    def __init__(self):
        self.msgs: dict[int, bytes] = {}
        self.uidnext = 100

    def add(self, raw: bytes) -> int:
        uid = self.uidnext
        self.msgs[uid] = raw
        self.uidnext += 1
        return uid

    def factory(self):
        world = self

        class Conn:
            def login(self, u, p):
                return "OK", [b"ok"]

            def select(self, box, readonly=False):
                return "OK", [str(len(world.msgs)).encode()]

            def status(self, box, what):
                return "OK", [f'"INBOX" (UIDNEXT {world.uidnext} UIDVALIDITY 7)'.encode()]

            def uid(self, cmd, *args):
                if cmd == "SEARCH":
                    lo = int(re.search(r"UID (\d+):", args[-1]).group(1))
                    uids = sorted(u for u in world.msgs if u >= lo) or ([max(world.msgs)] if world.msgs else [])
                    return "OK", [" ".join(map(str, uids)).encode()]
                if cmd == "FETCH":
                    out = []
                    for i, u in enumerate(int(x) for x in args[0].split(",")):
                        raw = world.msgs[u]
                        if "HEADER.FIELDS" in args[1]:
                            head = raw.split(b"\n\n", 1)[0] + b"\n\n"
                            out += [(f"{i + 1} (UID {u} RFC822.SIZE {len(raw)} BODY[HEADER.FIELDS] {{{len(head)}}}".encode(), head), b")"]
                        else:
                            out += [(f"{i + 1} (UID {u} BODY[] {{{len(raw)}}}".encode(), raw), b")"]
                    return "OK", out
                raise AssertionError(cmd)

            def logout(self):
                pass
        return Conn()


def mail(frm, to, subject, body, in_reply_to=None, extra=None) -> bytes:
    m = EmailMessage()
    m["From"], m["To"], m["Subject"], m["Message-ID"] = frm, to, subject, make_msgid()
    if in_reply_to:
        m["In-Reply-To"] = m["References"] = in_reply_to
    for k, v in (extra or {}).items():
        m[k] = v
    m.set_content(body)
    return m.as_bytes()


# -- fake sheet with a Leads tab ---------------------------------------------------------------
def lead(n, name, *, email="", phones="", whatsapp="", priority="Medium", category="Cafe", status="New", person="", usp=""):
    return {"Lead ID": f"RQ-{n:05d}", "Business Name": name, "Category": category, "Area": "Salt Lake",
            "Phones": phones, "WhatsApp": whatsapp, "Emails": email, "Priority": priority, "Contact Person": person,
            "Key": f"key{n}", "Status": status, "USP": usp}


def sheet_with(leads):
    sess = FakeSheetsSession()
    sess.tabs["Leads"] = {"id": 9, "rows": [list(LEAD_COLUMNS)] + [[r.get(c, "") for c in LEAD_COLUMNS] for r in leads]}
    return sess, SheetsClient("sheet", session=sess)


def tab(sess, name):
    rows = sess.tabs[name]["rows"]
    return [dict(zip(rows[0], r)) for r in rows[1:] if any(str(x) for x in r)]


def status_of(sess, key):
    return next(r["Status"] for r in tab(sess, "Leads") if r["Key"] == key)


def cfg_with(**email):
    e = {"start_per_day": 3, "step": 0, "max_per_day": 40, "max_per_run": 8, **email}
    return make_config(outreach={"sender": SENDER, "email": e,
                                 "whatsapp": {"start_per_day": 2, "step": 0, "max_per_day": 2, "include_mobiles": False}})


def runner(cfg, store, client, clock, smtp, imap=None, live=True, **kw):
    sender = GmailSender("me@gmail.com", "abcd efgh ijkl mnop", smtp_factory=smtp.factory)
    inbox = GmailInbox("me@gmail.com", "abcd efgh ijkl mnop", imap_factory=imap.factory) if imap else None
    return Outreach(cfg, store, client=client, sender=sender, inbox=inbox, live=live, now_fn=clock, sleep_fn=clock.sleep, **kw)


LEADS = [
    lead(1, "Leaf Cafe", email="hello@leafcafe.in", phones="+91 98300 11111 (mobile)", priority="High", person="Asha Roy (Owner)"),
    lead(2, "Brew Corner", email="brew@gmail.com", phones="+91 33 2222 3333 (landline)", priority="Low"),
    lead(3, "Royal Banquet", email="events@royalbanquet.in", phones="+91 98300 33333 (mobile)", priority="Medium",
         category="Banquet"),
    lead(4, "Leaf Cafe Branch 2", email="info@leafcafe.in", priority="High"),      # same domain as lead 1
    lead(5, "Tea Stall", phones="+91 98300 55555 (mobile)", whatsapp="+91 98300 55555", priority="High"),
    lead(6, "Customer Cafe", email="owner@customercafe.in", priority="High", status="Customer"),
]


# ==============================================================================================
def test_dry_run_previews_and_sends_nothing(tmp_path):
    sess, client = sheet_with(LEADS)
    smtp, clock = SmtpWorld(), Clock(ts(2026, 10, 14, 11))
    o = runner(cfg_with(), OutreachStore(str(tmp_path / "o.sqlite")), client, clock, smtp, live=False)
    code, s = o.run()
    assert code == 0, s
    assert smtp.sent == [] and smtp.logins == 1                  # only a login check
    preview = tab(sess, "Email Preview")
    assert [p["Business"] for p in preview] == ["Leaf Cafe", "Royal Banquet", "Brew Corner"]   # priority order, 3/day
    body = preview[0]["Body"]
    assert body.startswith("Hi Asha,") and "Green Supply Co" in body and 'reply "no"' in body
    assert "http" not in body and "www." not in body             # no links in cold e-mails
    assert all(status_of(sess, f"key{i}") in ("New", "Customer") for i in range(1, 7))
    assert "Gmail login OK" in "; ".join(s["notes"])


def test_live_sends_paced_in_priority_order_and_writes_status(tmp_path):
    sess, client = sheet_with(LEADS)
    smtp, clock = SmtpWorld(), Clock(ts(2026, 10, 14, 18))       # last hour of the window: whole quota now
    store = OutreachStore(str(tmp_path / "o.sqlite"))
    code, s = runner(cfg_with(), store, client, clock, smtp).run()
    assert code == 0, s
    sent_to = [m["To"] for m in smtp.sent]
    assert sent_to == ["hello@leafcafe.in", "events@royalbanquet.in", "brew@gmail.com"]
    assert "info@leafcafe.in" not in sent_to                   # one conversation per company domain
    assert "owner@customercafe.in" not in sent_to              # owner's own Status = hands off
    assert len(clock.slept) == 2 and all(75 <= g <= 210 for g in clock.slept)
    m = smtp.sent[0]
    assert m["List-Unsubscribe"] and m.get_content_type() == "text/plain"
    assert status_of(sess, "key1") == "Emailed" and status_of(sess, "key6") == "Customer"
    assert len(tab(sess, "Outreach")) == 3 and tab(sess, "Outreach")[0]["Stage"] == "Waiting for reply"
    # same day again: the 3/day limit is used up
    code, s = runner(cfg_with(), store, client, clock, smtp).run()
    assert len(smtp.sent) == 3


def test_follow_ups_are_threaded_then_the_sequence_ends(tmp_path):
    sess, client = sheet_with(LEADS[:1])
    smtp, clock = SmtpWorld(), Clock(ts(2026, 10, 14, 18))
    store = OutreachStore(str(tmp_path / "o.sqlite"))
    runner(cfg_with(), store, client, clock, smtp).run()
    first = smtp.sent[0]
    clock.t = ts(2026, 10, 17, 18)                               # +3 days (Saturday)
    runner(cfg_with(), store, client, clock, smtp).run()
    fu1 = smtp.sent[1]
    assert fu1["Subject"] == "Re: " + first["Subject"] and fu1["In-Reply-To"] == first["Message-ID"]
    assert status_of(sess, "key1") == "Emailed (follow-up 1)"
    clock.t = ts(2026, 10, 21, 18)                               # +7 days
    runner(cfg_with(), store, client, clock, smtp).run()
    assert len(smtp.sent) == 3 and first["Message-ID"] in smtp.sent[2]["References"]
    clock.t = ts(2026, 10, 28, 18)
    runner(cfg_with(), store, client, clock, smtp).run()
    assert len(smtp.sent) == 3                                   # no fourth e-mail
    assert status_of(sess, "key1") == "Emailed - no reply"


def test_positive_reply_stops_sequence_alerts_owner_and_queues_whatsapp(tmp_path):
    sess, client = sheet_with(LEADS[:1])
    smtp, imap, clock = SmtpWorld(), ImapWorld(), Clock(ts(2026, 10, 14, 18))
    imap.add(mail("friend@x.com", "me@gmail.com", "hi", "unrelated mail"))   # old mail is never read
    store = OutreachStore(str(tmp_path / "o.sqlite"))
    runner(cfg_with(), store, client, clock, smtp, imap).run()
    first = smtp.sent[0]
    imap.add(mail("Asha <hello@leafcafe.in>", "me@gmail.com", "Re: " + first["Subject"],
                  "Yes please send the price list.\n\nOn Wed, Ravi wrote:\n> plants for Leaf Cafe", in_reply_to=first["Message-ID"]))
    clock.t = ts(2026, 10, 15, 11)
    code, s = runner(cfg_with(), store, client, clock, smtp, imap).run()
    assert s["positive"] == 1
    assert status_of(sess, "key1") == "Interested - call now"
    reply = tab(sess, "Replies")[0]
    assert reply["Reply Type"] == "Interested" and reply["Reply"].startswith("Yes please") and "wa.me/919830011111" in reply["WhatsApp Chat"]
    assert "facebook.com/ads/library" in reply["Their Ads (Meta)"]
    wa = tab(sess, "WhatsApp Queue")
    assert len(wa) == 1 and wa[0]["Why"].startswith("Replied 'yes'") and wa[0]["Open Chat"].startswith("https://wa.me/919830011111?text=")
    alert = smtp.to("owner@example.com")
    assert len(alert) == 1 and "Leaf Cafe" in alert[0].get_content()
    clock.t = ts(2026, 10, 17, 18)
    runner(cfg_with(), store, client, clock, smtp, imap).run()
    assert len(smtp.to("hello@leafcafe.in")) == 1                 # replied: no follow-up


def test_sender_phone_and_alert_address_can_come_from_secrets(tmp_path, monkeypatch):
    monkeypatch.setenv("OUTREACH_SENDER_PHONE", "+91 98765 43210")
    sess, client = sheet_with(LEADS[:1])
    smtp, imap, clock = SmtpWorld(), ImapWorld(), Clock(ts(2026, 10, 14, 18))
    store = OutreachStore(str(tmp_path / "o.sqlite"))
    cfg = cfg_with()
    cfg["outreach"]["sender"] = {**SENDER, "phone": "", "notify_email": ""}
    runner(cfg, store, client, clock, smtp, imap).run()
    first = smtp.sent[0]
    assert "+91 98765 43210" in first.get_content()                     # the secret fills the signature
    imap.add(mail("Asha <hello@leafcafe.in>", "me@gmail.com", "Re: " + first["Subject"], "Yes, send rates",
                  in_reply_to=first["Message-ID"]))
    clock.t = ts(2026, 10, 15, 11)
    runner(cfg, store, client, clock, smtp, imap).run()
    assert len(smtp.to("me@gmail.com")) == 1                            # no alert address: the outreach Gmail gets it
    monkeypatch.setenv("OUTREACH_NOTIFY_EMAIL", "boss@example.com")
    assert Outreach(cfg, store, live=False, use_sheet=False).o["sender"]["notify_email"] == "boss@example.com"
    assert cfg["outreach"]["sender"]["notify_email"] == ""              # the config itself is not changed


def test_not_interested_reply_opts_out_everywhere(tmp_path):
    sess, client = sheet_with(LEADS[:1])
    smtp, imap, clock = SmtpWorld(), ImapWorld(), Clock(ts(2026, 10, 14, 18))
    store = OutreachStore(str(tmp_path / "o.sqlite"))
    runner(cfg_with(), store, client, clock, smtp, imap).run()
    imap.add(mail("hello@leafcafe.in", "me@gmail.com", "Re: x", "Not interested, please remove us."))
    clock.t = ts(2026, 10, 17, 18)
    runner(cfg_with(), store, client, clock, smtp, imap).run()
    assert status_of(sess, "key1") == "Not interested (opted out)"
    dnc = {r["Email or Phone"] for r in tab(sess, "Do Not Contact")}
    assert {"hello@leafcafe.in", "+919830011111"} <= dnc
    assert len(smtp.to("hello@leafcafe.in")) == 1


def test_bad_address_and_bounce_message_are_handled_without_stopping(tmp_path):
    def fail(msg):
        if msg["To"] == "hello@leafcafe.in":
            return smtplib.SMTPRecipientsRefused({msg["To"]: (550, b"5.1.1 The email account that you tried to reach does not exist")})
    sess, client = sheet_with(LEADS)
    smtp, imap, clock = SmtpWorld(fail=fail), ImapWorld(), Clock(ts(2026, 10, 14, 18))
    store = OutreachStore(str(tmp_path / "o.sqlite"))
    code, s = runner(cfg_with(), store, client, clock, smtp, imap).run()
    assert [m["To"] for m in smtp.sent] == ["events@royalbanquet.in", "brew@gmail.com"]   # carried on after the bad one
    assert status_of(sess, "key1") == "Email bounced"
    imap.add(mail("Mail Delivery Subsystem <mailer-daemon@googlemail.com>", "me@gmail.com",
                  "Delivery Status Notification (Failure)", "Address not found: brew@gmail.com",
                  extra={"X-Failed-Recipients": "brew@gmail.com"}))
    clock.t = ts(2026, 10, 15, 11)
    code, s = runner(cfg_with(), store, client, clock, smtp, imap).run()
    assert s["bounces"] == 1 and status_of(sess, "key2") == "Email bounced"
    assert {"hello@leafcafe.in", "brew@gmail.com"} <= {r["Email or Phone"] for r in tab(sess, "Do Not Contact")}


def test_gmail_limit_pauses_sending_until_tomorrow(tmp_path):
    def fail(msg):
        if msg["To"] == "events@royalbanquet.in":
            return smtplib.SMTPDataError(550, b"5.4.5 Daily user sending limit exceeded.")
    sess, client = sheet_with(LEADS)
    smtp, clock = SmtpWorld(fail=fail), Clock(ts(2026, 10, 14, 18))
    store = OutreachStore(str(tmp_path / "o.sqlite"))
    code, s = runner(cfg_with(), store, client, clock, smtp).run()
    assert code == 2 and len(smtp.sent) == 1 and any("PAUSED" in n for n in s["notes"])
    clock.t = ts(2026, 10, 14, 18, 20)
    code, s = runner(cfg_with(), store, client, clock, smtp).run()
    assert len(smtp.sent) == 1 and any("paused until" in n for n in s["notes"])


def test_nothing_is_sent_outside_business_hours_or_on_sunday(tmp_path):
    sess, client = sheet_with(LEADS)
    smtp = SmtpWorld()
    store = OutreachStore(str(tmp_path / "o.sqlite"))
    for when in (ts(2026, 10, 18, 12), ts(2026, 10, 14, 21), ts(2026, 10, 14, 8)):     # Sunday, evening, early
        code, s = runner(cfg_with(), store, client, Clock(when), smtp).run()
        assert smtp.sent == [] and any("no e-mails this run" in n for n in s["notes"])


def test_unexpected_error_skips_one_lead_only(tmp_path):
    def fail(msg):
        if msg["To"] == "events@royalbanquet.in":
            return ValueError("odd character")
    sess, client = sheet_with(LEADS)
    smtp, clock = SmtpWorld(fail=fail), Clock(ts(2026, 10, 14, 18))
    code, s = runner(cfg_with(), OutreachStore(str(tmp_path / "o.sqlite")), client, clock, smtp).run()
    assert [m["To"] for m in smtp.sent] == ["hello@leafcafe.in", "brew@gmail.com"]
    assert any("skipped" in n for n in s["notes"])


def test_whatsapp_queue_results_and_not_on_whatsapp(tmp_path):
    leads = [lead(i, f"Shop {i}", whatsapp=f"+91 98300 0000{i}", priority="High") for i in range(1, 5)]
    leads.append(lead(9, "Mobile Only", phones="+91 98300 99999 (mobile)", priority="High"))
    sess, client = sheet_with(leads)
    smtp, clock = SmtpWorld(), Clock(ts(2026, 10, 14, 11))
    store = OutreachStore(str(tmp_path / "o.sqlite"))
    runner(cfg_with(), store, client, clock, smtp, live=False).run()
    wa = tab(sess, "WhatsApp Queue")
    assert [r["Business"] for r in wa] == ["Shop 1", "Shop 2"]                   # daily cap 2
    assert wa[0]["Open Chat"].startswith("https://wa.me/919830000001?text=") and "STOP" in wa[0]["Message"]
    # owner marks the results in the sheet
    rows = sess.tabs["WhatsApp Queue"]["rows"]
    res_col = rows[0].index("Result")
    rows[1][res_col], rows[2][res_col] = "Not on WhatsApp", "Not interested"
    clock.t = ts(2026, 10, 15, 11)
    runner(cfg_with(), store, client, clock, smtp, live=False).run()
    wa = tab(sess, "WhatsApp Queue")
    assert [r["Business"] for r in wa] == ["Shop 1", "Shop 2", "Shop 3", "Shop 4"]   # next two; none queued twice
    assert store.one("SELECT result FROM wa WHERE phone='+919830000001'")["result"] == "not_on_whatsapp"
    assert "+919830000002" in {r["Email or Phone"] for r in tab(sess, "Do Not Contact")}
    assert "Mobile Only" not in [r["Business"] for r in wa]              # mobiles only when include_mobiles = true
    # next day nothing new is added while two rows are still waiting for the owner
    clock.t = ts(2026, 10, 16, 11)
    runner(cfg_with(), store, client, clock, smtp, live=False).run()
    assert len(tab(sess, "WhatsApp Queue")) == 4


def test_whatsapp_mobiles_queued_and_next_number_tried_when_not_on_whatsapp(tmp_path):
    leads = [lead(1, "Two Mobiles", phones="+91 98300 11111 (mobile)\n+91 98300 22222 (mobile)", priority="High"),
             lead(2, "Landline Only", phones="+91 33 2222 3333 (landline)", priority="High"),
             lead(3, "Has Email", email="a@hasemail.in", phones="+91 98300 33333 (mobile)", priority="High"),
             lead(4, "Third Shop", phones="+91 98300 44444 (mobile)")]
    sess, client = sheet_with(leads)
    smtp, clock = SmtpWorld(), Clock(ts(2026, 10, 14, 11))
    store = OutreachStore(str(tmp_path / "o.sqlite"))
    cfg = cfg_with()
    cfg["outreach"]["whatsapp"].update(include_mobiles=True, start_per_day=1, max_per_day=1)
    runner(cfg, store, client, clock, smtp, live=False).run()
    wa = tab(sess, "WhatsApp Queue")
    assert [(r["Business"], r["Number"]) for r in wa] == [("Two Mobiles", "+91 98300 11111")]
    assert wa[0]["Why"].startswith("Mobile number")
    rows = sess.tabs["WhatsApp Queue"]["rows"]
    rows[1][rows[0].index("Result")] = "Not on WhatsApp"
    clock.t = ts(2026, 10, 15, 11)
    runner(cfg, store, client, clock, smtp, live=False).run()
    # the same lead's other mobile is tried next; landlines and e-mail leads are never queued
    assert [r["Number"] for r in tab(sess, "WhatsApp Queue")] == ["+91 98300 11111", "+91 98300 22222"]
    rows = sess.tabs["WhatsApp Queue"]["rows"]
    rows[2][rows[0].index("Result")] = "Sent"
    clock.t = ts(2026, 10, 16, 11)
    runner(cfg, store, client, clock, smtp, live=False).run()
    assert [r["Business"] for r in tab(sess, "WhatsApp Queue")] == ["Two Mobiles", "Two Mobiles", "Third Shop"]


def test_whatsapp_queue_adds_one_day_s_batch_and_tops_up_when_the_limit_rises(tmp_path):
    leads = [lead(i, f"Shop {i}", whatsapp=f"+91 98300 0000{i}", priority="High") for i in range(1, 6)]
    sess, client = sheet_with(leads)
    smtp, clock = SmtpWorld(), Clock(ts(2026, 10, 14, 11))
    store = OutreachStore(str(tmp_path / "o.sqlite"))
    cfg = cfg_with()                                                   # 2 a day
    runner(cfg, store, client, clock, smtp, live=False).run()
    rows = sess.tabs["WhatsApp Queue"]["rows"]
    col = rows[0].index("Result")
    rows[1][col] = rows[2][col] = "Sent"
    clock.t = ts(2026, 10, 14, 15)
    runner(cfg, store, client, clock, smtp, live=False).run()
    assert len(tab(sess, "WhatsApp Queue")) == 2                       # today's 2 are done: nothing more today
    cfg["outreach"]["whatsapp"].update(start_per_day=4, max_per_day=4)
    clock.t = ts(2026, 10, 14, 16)
    runner(cfg, store, client, clock, smtp, live=False).run()
    assert [r["Business"] for r in tab(sess, "WhatsApp Queue")] == ["Shop 1", "Shop 2", "Shop 3", "Shop 4"]


def test_messages_not_sent_on_a_day_stay_waiting_and_the_next_days_come_on_top(tmp_path):
    from leadgen.outreach import wa_queue

    leads = [lead(i, f"Shop {i}", whatsapp=f"+91 98300 000{i:02d}", priority="High") for i in range(1, 30)]
    sess, client = sheet_with(leads)
    smtp, clock = SmtpWorld(), Clock(ts(2026, 10, 14, 11))
    store = OutreachStore(str(tmp_path / "o.sqlite"))
    cfg = cfg_with()                                                   # 2 a day, +1 after each day of sending
    cfg["outreach"]["whatsapp"].update(max_waiting_days=3, step=1, step_every_days=1, max_per_day=10)
    run = lambda: runner(cfg, store, client, clock, smtp, live=False).run()  # noqa: E731
    run()
    clock.t = ts(2026, 10, 14, 15)
    run()
    assert len(wa_queue.pending(client, "WhatsApp Queue")) == 2       # the day's 2, no more that day
    clock.t = ts(2026, 10, 15, 11)                                     # nothing sent on the 14th
    run()
    clock.t = ts(2026, 10, 16, 11)                                     # ... nor on the 15th
    run()
    waiting = wa_queue.pending(client, "WhatsApp Queue")
    assert [w["date"] for w in waiting] == ["2026-10-14"] * 2 + ["2026-10-15"] * 2 + ["2026-10-16"] * 2   # oldest first
    clock.t = ts(2026, 10, 17, 11)
    run()
    assert len(wa_queue.pending(client, "WhatsApp Queue")) == 6        # at most 3 days' worth waiting: none added
    rows = sess.tabs["WhatsApp Queue"]["rows"]                         # all sent in one go on the 17th
    col = rows[0].index("Result")
    for r in rows[1:7]:
        r[col] = "Sent"
    clock.t = ts(2026, 10, 17, 12)
    run()
    assert [w["date"] for w in wa_queue.pending(client, "WhatsApp Queue")] == ["2026-10-17"] * 2   # room again
    clock.t = ts(2026, 10, 18, 11)
    run()
    # one day of sending (the 17th), not three: the limit rose by one step (3), not three steps (5)
    assert [w["date"] for w in wa_queue.pending(client, "WhatsApp Queue")] == ["2026-10-17"] * 2 + ["2026-10-18"] * 3


def test_a_message_queued_with_the_old_price_line_goes_out_without_it(tmp_path):
    from urllib.parse import unquote

    from leadgen.outreach import wa_queue
    from leadgen.outreach.whatsapp import wa_link

    sess, client = sheet_with([])
    old = "Hello team,\n\nIt's a one-time price from ₹3,000, no monthly fees. I've attached a two-page overview (PDF)."
    sess.tabs["WhatsApp Queue"] = {"id": 3, "rows": [wa_queue.COLS, ["2026-10-14", "RQ-1", "Leaf Cafe", "", "", "+91 98300 11111",
                                                                   "", old, wa_link("+919830011111", old), "", "k1"]]}
    (item,) = wa_queue.pending(client, "WhatsApp Queue", "We also track your new Google reviews every month.")
    text = unquote(item["link"].split("?text=")[1])
    assert "₹" not in text and "price" not in text
    assert "We also track your new Google reviews every month. I've attached a two-page overview (PDF)." in text
    assert item["link"].startswith("https://wa.me/919830011111?text=")


def test_whatsapp_limit_warms_up_with_days_actually_sent(tmp_path):
    store = OutreachStore(str(tmp_path / "o.sqlite"))
    cfg = make_config(outreach={"sender": SENDER})       # defaults: 20/day, +10 every 3 days with sends, max 50
    assert cfg["outreach"]["whatsapp"]["include_mobiles"] is True
    o = Outreach(cfg, store, live=False, use_sheet=False, sender=None, inbox=None)
    assert o._wa_cap("2026-11-01") == 20

    def day(d, result):
        store.conn.execute("INSERT INTO wa(phone,lead_key,lead_id,business,reason,queued_day,result,updated_at) "
                           "VALUES(?,?,?,?,?,?,?,?)", (f"+91983000{d:04d}", f"k{d}", "", "", "mobile", f"2026-10-{d:02d}", result, 0))
    for d in range(1, 4):
        day(d, "not_on_whatsapp")                        # nothing actually sent: no warm-up
    assert o._wa_cap("2026-11-01") == 20
    for d in range(4, 10):
        day(d, "sent")
    assert o._wa_cap("2026-11-01") == 40
    for d in range(10, 25):
        day(d, "replied")
    assert o._wa_cap("2026-11-01") == 50


def test_owner_do_not_contact_and_lost_memory_never_double_email(tmp_path):
    leads = [lead(1, "Already Emailed", email="a@shop1.in", status="Emailed", priority="High"),
             lead(2, "Blocked Shop", email="b@shop2.in", priority="High"),
             lead(3, "Fine Shop", email="c@shop3.in")]
    sess, client = sheet_with(leads)
    sess.tabs["Do Not Contact"] = {"id": 20, "rows": [["Email or Phone", "Reason", "Added", "Source"], ["b@shop2.in", "asked", "", ""]]}
    smtp, clock = SmtpWorld(), Clock(ts(2026, 10, 14, 18))
    runner(cfg_with(), OutreachStore(str(tmp_path / "o.sqlite")), client, clock, smtp).run()
    assert [m["To"] for m in smtp.sent] == ["c@shop3.in"]


def test_daily_limit_warms_up_slowly(tmp_path):
    store = OutreachStore(str(tmp_path / "o.sqlite"))
    cfg = make_config(outreach={"sender": SENDER})       # defaults: 15/day, +5 every 3 sending days, max 40
    o = Outreach(cfg, store, live=True, use_sheet=False, sender=None, inbox=None)
    assert o._daily_cap("2026-11-01") == 15
    for d in range(1, 13):
        store.conn.execute("INSERT INTO sends(email,lead_key,step,sent_at,day,status) VALUES('x','k',1,0,?,'sent')", (f"2026-10-{d:02d}",))
    assert o._daily_cap("2026-11-01") == 35
    for d in range(13, 31):
        store.conn.execute("INSERT INTO sends(email,lead_key,step,sent_at,day,status) VALUES('x','k',1,0,?,'sent')", (f"2026-10-{d:02d}",))
    assert o._daily_cap("2026-11-01") == 40


def test_reply_classification():
    assert classify_reply("Re: plants", "Yes, please send the price list") == "positive"
    assert classify_reply("Re: plants", "haan ji, bhejiye") == "positive"
    assert classify_reply("Re: plants", "No") == "negative"
    assert classify_reply("Re: plants", "no, but send me your catalogue") == "positive"
    assert classify_reply("Re: plants", "Not interested, thanks") == "negative"
    assert classify_reply("unsubscribe", "") == "negative"
    assert classify_reply("Automatic reply: away", "I am out of office") == "auto"
    assert classify_reply("Re: plants", "Who gave you my number?") == "other"
    assert new_text("Sure\n\nOn Mon, X wrote:\n> old") == "Sure"


def test_smtp_errors_are_classified():
    assert classify_smtp_error(550, "5.4.5 Daily user sending limit exceeded") == "limit"
    assert classify_smtp_error(550, "5.1.1 The email account that you tried to reach does not exist") == "invalid"
    assert classify_smtp_error(421, "4.7.0 Try again later") == "temp"


def test_live_mode_refuses_to_start_without_sender_details(tmp_path):
    sess, client = sheet_with(LEADS)
    cfg = make_config()                                   # empty [outreach.sender]
    smtp = SmtpWorld()
    code, s = runner(cfg, OutreachStore(str(tmp_path / "o.sqlite")), client, Clock(ts(2026, 10, 14, 18)), smtp).run()
    assert code == 1 and smtp.sent == [] and "sender" in s["notes"][0]


def test_first_email_quotes_the_usp_stays_short_and_usp_leads_go_first(tmp_path):
    leads = [lead(1, "Plain Cafe", email="hi@plaincafe.in", priority="High"),
             lead(2, "Peter Cat", email="info@petercat.in", priority="High", category="Restaurant",
                  usp="Iconic Park Street restaurant famous for its Chelo Kebab since 1975")]
    sess, client = sheet_with(leads)
    smtp, clock = SmtpWorld(), Clock(ts(2026, 10, 14, 11))
    runner(cfg_with(start_per_day=1), OutreachStore(str(tmp_path / "o.sqlite")), client, clock, smtp, live=False).run()
    preview = tab(sess, "Email Preview")
    assert [p["Business"] for p in preview] == ["Peter Cat"]                 # the personalised one first
    body = preview[0]["Body"]
    assert 'liked this line on your website: "Iconic Park Street restaurant famous for its Chelo Kebab since 1975".' in body
    assert 50 <= len(body.split()) <= 150 and "http" not in body


def test_paused_email_sends_only_a_manual_test_batch(tmp_path):
    sess, client = sheet_with(LEADS)
    store = OutreachStore(str(tmp_path / "o.sqlite"))
    cfg = cfg_with()
    cfg["outreach"]["email"]["enabled"] = False
    smtp, clock = SmtpWorld(), Clock(ts(2026, 10, 14, 11))
    code, s = runner(cfg, store, client, clock, smtp).run()                   # the scheduled run: nothing goes out
    assert smtp.sent == [] and any("paused" in n for n in s["notes"])
    code, s = runner(cfg, store, client, clock, smtp, max_emails=1).run()     # the owner's test: exactly one
    assert len(smtp.sent) == 1 and s["new"] == 1


def test_one_business_listed_twice_gets_one_email(tmp_path):
    leads = [lead(1, "Mayur Residency", email="res@itsindia.in", priority="High"),
             lead(2, "Mayur Residency Kolkata", email="kolkata@mayurhotels.in", priority="High"),
             lead(3, "Other Hotel", email="hi@otherhotel.in", priority="High")]
    leads[0]["Website"] = leads[1]["Website"] = "https://mayurhotels.in/"
    sess, client = sheet_with(leads)
    smtp, clock = SmtpWorld(), Clock(ts(2026, 10, 14, 11))
    runner(cfg_with(start_per_day=5), OutreachStore(str(tmp_path / "o.sqlite")), client, clock, smtp, max_emails=3).run()
    assert sorted(m["To"] for m in smtp.sent) == ["hi@otherhotel.in", "res@itsindia.in"]


def test_wrong_gmail_password_touches_no_lead(tmp_path):
    sess, client = sheet_with(LEADS)
    smtp, clock = SmtpWorld(auth_ok=False), Clock(ts(2026, 10, 14, 11))
    code, s = runner(cfg_with(), OutreachStore(str(tmp_path / "o.sqlite")), client, clock, smtp, max_emails=2).run()
    assert code == 2 and smtp.sent == [] and any("Gmail refused the login" in n for n in s["notes"])
    assert all(status_of(sess, f"key{i}") in ("New", "Customer") for i in range(1, 7))


def test_unreachable_gmail_stops_at_the_first_failure(tmp_path):
    sess, client = sheet_with(LEADS)
    tries = []

    def fail(msg):
        tries.append(msg["To"])
        return OSError("timed out")
    smtp, clock = SmtpWorld(fail=fail), Clock(ts(2026, 10, 14, 11))
    code, s = runner(cfg_with(), OutreachStore(str(tmp_path / "o.sqlite")), client, clock, smtp, max_emails=3).run()
    assert code == 2 and len(set(tries)) == 1 and any("could not reach Gmail" in n for n in s["notes"])


def test_gmail_hanging_up_during_login_is_reported_as_a_password_problem():
    class HangUp(SmtpWorld):
        def factory(self, host, port, timeout=None):
            conn = super().factory(host, port, timeout)

            def login(user, pw):
                raise smtplib.SMTPServerDisconnected("Connection unexpectedly closed")
            conn.login = login
            return conn
    sender = GmailSender("me@gmail.com", "my normal password", smtp_factory=HangUp().factory)
    problem = sender.check()
    assert "Gmail refused the login" in problem and "App Password" in problem
    res = sender.send(build_message(sender_name="x", sender_addr="me@gmail.com", to="a@b.in", subject="s", body="b"))
    assert res.status == "auth"


def test_owner_gets_a_blind_copy_and_a_check_only_run_sends_nothing(tmp_path):
    sess, client = sheet_with(LEADS)
    store = OutreachStore(str(tmp_path / "o.sqlite"))
    smtp, clock = SmtpWorld(), Clock(ts(2026, 10, 14, 11))
    code, s = runner(cfg_with(), store, client, clock, smtp, max_emails=1, bcc="owner@example.com").run()
    assert code == 0 and len(smtp.sent) == 1
    m = smtp.sent[0]
    assert m["To"] == "hello@leafcafe.in" and m["Bcc"] == "owner@example.com"   # smtplib copies it there, header dropped
    code, s = runner(cfg_with(), store, client, clock, smtp, max_emails=0).run()
    assert code == 0 and len(smtp.sent) == 1 and s["new"] == 0
    assert any("check only" in n for n in s["notes"])


def test_a_campaign_footer_replaces_the_standard_one_and_the_address_is_written_tidily(tmp_path):
    sess, client = sheet_with(LEADS)
    footer = '{sender_business}\nWhatsApp/phone: {sender_phone}\n\n{sender_address} · Not interested? Reply "no".'
    cfg = cfg_with(start_per_day=1, footer=footer)
    cfg["outreach"]["sender"] = {**SENDER, "postal_address": "daspara, rishra , west bengal 712250 , kolkata india"}
    runner(cfg, OutreachStore(str(tmp_path / "o.sqlite")), client, Clock(ts(2026, 10, 14, 11)), SmtpWorld(),
           live=False).run()
    body = tab(sess, "Email Preview")[0]["Body"]
    assert body.endswith('Green Supply Co\nWhatsApp/phone: +91 90000 00000\n\n'
                         'Daspara, Rishra, West Bengal 712250, Kolkata India · Not interested? Reply "no".')
    assert "erase" not in body and "public listing" not in body


def test_us_emails_are_paused_and_end_with_the_address_and_a_way_to_say_no():
    # The owner paused sending until the new texts are approved; US law (CAN-SPAM) wants both in every e-mail.
    from leadgen.config import load_config
    from leadgen.outreach.templates import tidy_address

    from pathlib import Path

    e = load_config(str(Path(__file__).resolve().parent.parent / "config/us/outreach.toml"))["outreach"]["email"]
    assert e["enabled"] is False
    assert "{sender_address}" in e["footer"] and 'Reply "no"' in e["footer"] and "erase" not in e["footer"]
    assert tidy_address("PO Box 12,  Rishra ,West Bengal 712250") == "PO Box 12, Rishra, West Bengal 712250"
    assert tidy_address("Musterstr. 1\n10115 Berlin") == "Musterstr. 1\n10115 Berlin"          # letters: lines kept


def test_while_email_is_paused_whatsapp_reaches_email_leads_and_they_are_not_emailed_on_top(tmp_path):
    leads = [lead(1, "Olive Bistro", email="hello@olivebistro.in", phones="+91 98300 11111 (mobile)", priority="High"),
             lead(2, "Saffron Cafe", email="hi@saffroncafe.in", phones="+91 33 2222 3333 (landline)", priority="High")]
    sess, client = sheet_with(leads)
    smtp, clock = SmtpWorld(), Clock(ts(2026, 10, 14, 11))
    store = OutreachStore(str(tmp_path / "o.sqlite"))
    cfg = cfg_with(start_per_day=5)
    cfg["outreach"]["email"]["enabled"] = False                      # India: e-mail waits for approval
    cfg["outreach"]["whatsapp"]["include_mobiles"] = True
    runner(cfg, store, client, clock, smtp).run()
    assert smtp.sent == [] and [r["Business"] for r in tab(sess, "WhatsApp Queue")] == ["Olive Bistro"]
    rows = sess.tabs["WhatsApp Queue"]["rows"]
    rows[1][rows[0].index("Result")] = "Sent"                         # the owner sent it from the tablet
    clock.t = ts(2026, 10, 15, 11)
    cfg["outreach"]["email"]["enabled"] = True                        # e-mail switched on later
    runner(cfg, store, client, clock, smtp).run()
    assert status_of(sess, "key1") == "WhatsApp sent"
    assert [m["To"] for m in smtp.sent] == ["hi@saffroncafe.in"]      # one channel at a time


def test_every_phone_number_is_tried_one_at_a_time_until_one_is_on_whatsapp(tmp_path):
    # India: landlines too (a business may run WhatsApp Business on its landline), after the mobiles
    leads = [lead(1, "Olive Bistro", phones="+91 80 4123 4567 (landline)\n+91 98450 11111 (mobile)", priority="High"),
             lead(2, "Saffron Lounge", phones="+91 80 4000 0001 (landline)", priority="High")]
    sess, client = sheet_with(leads)
    smtp, clock = SmtpWorld(), Clock(ts(2026, 10, 11, 11))
    store = OutreachStore(str(tmp_path / "o.sqlite"))
    cfg = cfg_with()
    cfg["outreach"]["whatsapp"].update(include_mobiles=True, include_landlines=True, start_per_day=5, max_per_day=5)
    runner(cfg, store, client, clock, smtp, live=False).run()
    wa = tab(sess, "WhatsApp Queue")
    assert [(r["Business"], r["Number"]) for r in wa] == [("Olive Bistro", "+91 98450 11111"),        # mobile first
                                                          ("Saffron Lounge", "+91 80 4000 0001")]
    assert wa[1]["Why"].startswith("Phone number (landline")
    rows = sess.tabs["WhatsApp Queue"]["rows"]
    col = rows[0].index("Result")
    rows[1][col] = rows[2][col] = "Not on WhatsApp"                # WhatsApp said so for both
    clock.t = ts(2026, 10, 11, 12)
    code, s = runner(cfg, store, client, clock, smtp, live=False).run()
    assert code == 0
    # Olive Bistro's other number comes next; Saffron Lounge has no other number: it is left, nothing breaks
    assert [r["Number"] for r in tab(sess, "WhatsApp Queue")] == ["+91 98450 11111", "+91 80 4000 0001", "+91 80 4123 4567"]
    assert store.scalar("SELECT COUNT(*) FROM wa WHERE result='not_on_whatsapp'") == 2


def test_the_whatsapp_message_can_be_the_first_emails_words_with_a_whatsapp_ending(tmp_path):
    leads = [lead(1, "Olive Bistro", phones="+91 98450 11111 (mobile)", priority="High", category="Restaurant",
                  usp="Wood-fired pizzas and a rooftop garden")]
    sess, client = sheet_with(leads)
    smtp, clock = SmtpWorld(), Clock(ts(2026, 10, 11, 11))
    cfg = cfg_with()
    cfg["outreach"]["offer"] = "We also track your new Google reviews every month."         # India's (no prices)
    cfg["outreach"]["whatsapp"].update(include_mobiles=True, same_as_email=True)
    runner(cfg, OutreachStore(str(tmp_path / "o.sqlite")), client, clock, smtp, live=False).run()
    (row,) = tab(sess, "WhatsApp Queue")
    text = row["Message"]
    assert text.startswith("Hello Olive Bistro team,\n\nI came across Olive Bistro and liked this line on your website: "
                           '"Wood-fired pizzas and a rooftop garden".')
    assert "more reviews help Olive Bistro show up higher on Google Maps" in text
    assert "every month. I've attached a two-page overview (PDF)" in text      # the PDF follows in the chat
    assert "₹" not in text and "price" not in text and "one-time" not in text
    assert text.endswith("Thanks,\nRavi Kumar\nGreen Supply Co\n\nNot interested? Just reply STOP and we won't message "
                         "you again.")
    assert "e-mail again" not in text and "WhatsApp/phone" not in text
    assert row["Open Chat"].startswith("https://wa.me/919845011111?text=Hello%20Olive%20Bistro%20team")


# ------------------------------------------------------------------ the sending plan and several Gmail accounts
def plan_leads(n=40):
    return [lead(i, f"Cafe {i}", email=f"hello@cafe{i}.in", priority="High") for i in range(1, n + 1)]


def plan_cfg(**email):
    cfg = cfg_with()
    cfg["outreach"]["email"].update({"plan": [[6, 12]], "plan_then": [6, 30], "max_per_run": 50, "window_start": "00:00",
                                     "window_end": "23:59", "days": ["mon", "tue", "wed", "thu", "fri", "sat", "sun"],
                                     "min_gap_seconds": 20, "max_gap_seconds": 30, **email})
    return cfg


def test_the_sending_plan_sends_each_hours_share_and_makes_up_missed_runs(tmp_path):
    sess, client = sheet_with(plan_leads())
    smtp, clock = SmtpWorld(), Clock(ts(2026, 10, 11, 19))
    store = OutreachStore(str(tmp_path / "o.sqlite"))
    run = lambda: runner(plan_cfg(), store, client, clock, smtp).run()  # noqa: E731
    clock.t = ts(2026, 10, 11, 17)
    runner(plan_cfg(), store, client, clock, smtp, live=False).run()          # a dry run: the plan does not start
    assert store.get("plan_started") is None and smtp.sent == []
    clock.t = ts(2026, 10, 11, 19)
    code, s = run()                                    # hour 0: the first hour's share of 12 in 6 hours
    assert code == 0 and len(smtp.sent) == 2 and s["daily_limit"] == 12 + 30 * 3
    clock.t = ts(2026, 10, 11, 20)
    run()
    assert len(smtp.sent) == 4                         # the next hour: 2 more
    clock.t = ts(2026, 10, 11, 23)                     # 2 runs missed (the night's lead search)
    run()
    assert len(smtp.sent) == 10                        # made up: the plan's 10 up to the end of hour 5
    clock.t = ts(2026, 10, 12, 1)                      # hour 6 on: 30 every 6 hours = 5 an hour
    run()
    assert len(smtp.sent) == 12 + 5
    # never more than max_per_24h in any 24 hours, follow-ups included, whatever the plan says
    store2 = OutreachStore(str(tmp_path / "o2.sqlite"))
    smtp2, clock2 = SmtpWorld(), Clock(ts(2026, 10, 11, 19))
    runner(plan_cfg(max_per_24h=3), store2, sheet_with(plan_leads())[1], clock2, smtp2).run()
    assert len(smtp2.sent) == 2
    clock2.t = ts(2026, 10, 11, 23)
    runner(plan_cfg(max_per_24h=3), store2, sheet_with(plan_leads())[1], clock2, smtp2).run()
    assert len(smtp2.sent) == 3


def test_a_new_gmail_address_in_an_accounts_place_starts_the_warm_up_again(tmp_path):
    sess, client = sheet_with(plan_leads())
    smtp, clock = SmtpWorld(), Clock(ts(2026, 11, 20, 19))
    store = OutreachStore(str(tmp_path / "o.sqlite"))
    runner(plan_cfg(), store, client, clock, smtp).run()                 # the old address: hour 0, 2 e-mails
    clock.t = ts(2026, 11, 22, 19)                                       # two days on: full speed, 5 an hour
    runner(plan_cfg(), store, client, clock, smtp).run()
    assert len(smtp.sent) >= 10                                          # caught up at full speed
    assert store.get("sender_address") == "me@gmail.com"
    old_start = store.get("plan_started")
    # Google locked it; the owner put a new account's address and app password in its place
    new = SmtpWorld()
    clock.t = ts(2026, 11, 29, 13)
    sender = GmailSender("new.outreach@gmail.com", "abcd efgh ijkl mnop", smtp_factory=new.factory)
    code, s = Outreach(plan_cfg(), store, client=client, sender=sender, live=True, now_fn=clock,
                       sleep_fn=clock.sleep).run()
    assert len(new.sent) == 2                                            # the first hour's share again, not 5 or more
    assert store.get("plan_started") > old_start and store.get("sender_address") == "new.outreach@gmail.com"
    assert any("new Gmail address new.outreach@gmail.com (was me@gmail.com)" in n for n in s["notes"])
    again = {m["To"] for m in new.sent} & {m["To"] for m in smtp.sent}
    assert all(m["Subject"].startswith("Re:") for m in new.sent if m["To"] in again)   # only the follow-ups due
    runner(plan_cfg(), OutreachStore(str(tmp_path / "dry.sqlite")), client, clock, SmtpWorld(), live=False).run()


def test_an_account_that_had_stopped_before_its_address_was_remembered_starts_the_warm_up_again(tmp_path):
    clock = Clock(ts(2026, 11, 20, 19))
    stores = [OutreachStore(str(tmp_path / f"o{i}.sqlite")) for i in (1, 2)]
    for store in stores:                                     # both accounts at full speed (the version before)
        client = sheet_with(plan_leads())[1]
        for h in range(0, 60, 1):
            clock.t = ts(2026, 11, 20, 19) + h * 3600
            runner(plan_cfg(), store, client, clock, SmtpWorld()).run()
        store.set("sender_address", None)                     # the version before remembered neither
        store.set("slow_start", None)
    keep, stopped = stores
    clock.t = ts(2026, 11, 29, 13)                           # account 2 sent nothing for days (Google locked it)
    for h in range(-30, 0):                                  # account 1 kept sending every hour
        clock.t = ts(2026, 11, 29, 13) + h * 3600
        with keep.tx():
            keep.conn.execute("INSERT INTO sends(email,lead_key,step,sent_at,day,status) VALUES(?,?,?,?,?,?)",
                              (f"x{h}@y.in", "k", 1, clock.t, "2026-11-29", "sent"))
    for h in range(-5, 0):                                   # account 2's new address: a first batch at full speed
        with stopped.tx():
            stopped.conn.execute("INSERT INTO sends(email,lead_key,step,sent_at,day,status) VALUES(?,?,?,?,?,?)",
                                 (f"n{h}@y.in", "k", 1, ts(2026, 11, 29, 13) + h * 3600, "2026-11-29", "sent"))
    clock.t = ts(2026, 11, 29, 13)
    started = [store.get("plan_started") for store in stores]
    for store in stores:
        runner(plan_cfg(), store, client, clock, SmtpWorld()).run()
    assert keep.get("plan_started") == started[0]            # account 1: carries on at full speed
    assert stopped.get("plan_started") > started[1]          # account 2's new address: the warm-up again
    assert keep.get("sender_address") == stopped.get("sender_address") == "me@gmail.com"


def test_a_new_account_in_india_starts_with_6_a_day_and_reaches_100_slowly():
    from leadgen.config import load_config
    from leadgen.outreach import plan as sending_plan

    e = load_config("config/in/outreach.toml")["outreach"]["email"]
    per_day = [round(sending_plan.allowed(e["new_account_plan"], e["plan_then"], 24 * (d + 1))
                     - sending_plan.allowed(e["new_account_plan"], e["plan_then"], 24 * d)) for d in range(20)]
    # 22-23 December 2026: 6, 8, 10, 15, 20, 30 ... 90, then 100 a day at most
    assert per_day[:12] == [6, 8, 10, 15, 20, 30, 40, 50, 60, 70, 80, 90] and set(per_day[12:]) == {100}
    assert per_day == sorted(per_day)                                    # never more one day than the next
    assert sending_plan.allowed(e["plan"], e["plan_then"], 24) == 60     # an older account: 60, then 70 ... 100


def test_several_gmail_accounts_each_email_their_own_share_and_keep_their_own_tab(tmp_path):
    from leadgen.outreach.engine import lead_lane

    leads = plan_leads(30)
    leads.append(lead(31, "Cafe 31 Branch", email="branch@cafe1.in", priority="High"))   # cafe1.in's other address
    sess, client = sheet_with(leads)
    clock = Clock(ts(2026, 10, 11, 19))
    worlds = [SmtpWorld(), SmtpWorld()]
    for i, world in enumerate(worlds, start=1):
        store = OutreachStore(str(tmp_path / f"o{i}.sqlite"))
        cfg = plan_cfg(max_per_run=50, plan=[[1, 40]])
        runner(cfg, store, client, clock, world, lane=(i, 2), whatsapp=i == 1, tab_suffix="" if i == 1 else " 2").run()
    first, second = ({m["To"] for m in w.sent} for w in worlds)
    assert first and second and not first & second                  # no business e-mailed from both accounts
    assert len(first | second) == 30                                # cafe1.in once only (one per domain)
    for addr in first:
        assert lead_lane(next(ld for ld in read_back(sess) if addr in ld.emails), 2) == 1
    assert {r["Email"] for r in tab(sess, "Outreach")} == first      # each account its own Outreach tab
    assert {r["Email"] for r in tab(sess, "Outreach 2")} == second


def read_back(sess):
    from leadgen.outreach.leads import parse_lead

    rows = sess.tabs["Leads"]["rows"]
    cfg = cfg_with()
    return [ld for ld in (parse_lead(dict(zip(rows[0], r)), i + 2, cfg) for i, r in enumerate(rows[1:])) if ld]


def test_an_account_never_emails_what_another_account_emailed_and_spreads_its_emails(tmp_path):
    leads = plan_leads(6)
    sess, client = sheet_with(leads)
    clock = Clock(ts(2026, 10, 11, 19))
    other = OutreachStore(str(tmp_path / "other.sqlite"))              # account 2 already e-mailed cafe1.in and cafe2.in
    for i in (1, 2):
        other.conn.execute("INSERT INTO threads(email,lead_key,lead_id,business,domain,stage,step,updated_at) "
                           "VALUES(?,?,?,?,?,'active',1,0)", (f"hello@cafe{i}.in", f"key{i}", f"RQ-0000{i}", f"Cafe {i}", f"cafe{i}.in"))
    other.conn.commit()
    smtp = SmtpWorld()
    cfg = plan_cfg(plan=[[1, 40]], spread_minutes=10, min_gap_seconds=60, max_gap_seconds=300)
    runner(cfg, OutreachStore(str(tmp_path / "mine.sqlite")), client, clock, smtp,
           also_stores=[str(tmp_path / "other.sqlite")]).run()
    sent = sorted(m["To"] for m in smtp.sent)
    assert sent == [f"hello@cafe{i}.in" for i in (3, 4, 5, 6)]           # never the other account's businesses
    assert all(110 <= gap <= 190 for gap in clock.slept)                 # 4 e-mails over 10 minutes: ~150 s apart


def test_addresses_from_the_website_go_first_and_ones_only_an_old_copy_showed_go_last(tmp_path):
    from leadgen.outreach.leads import _email_sources

    assert _email_sources("phone: website; email: archive, web search") == "archive, web search"
    assert _email_sources("email: website (structured data)") == "website (structured data)"
    assert _email_sources("phone: Google Maps") == "" and _email_sources(None) == ""
    leads = [lead(1, "Old Cafe", email="hi@oldcafe.in", priority="High"),
             lead(2, "Search Cafe", email="hi@searchcafe.in", priority="High"),
             lead(3, "Map Cafe", email="hi@mapcafe.in", priority="High"),
             lead(4, "Site Cafe", email="hi@sitecafe.in", priority="High")]
    for ld, src in zip(leads, ("phone: website; email: archive", "email: web search", "email: Overture Maps (open data)",
                               "email: website (structured data)")):
        ld["Contact Sources"] = src
    sess, client = sheet_with(leads)
    smtp, clock = SmtpWorld(), Clock(ts(2026, 10, 14, 11))
    runner(cfg_with(), OutreachStore(str(tmp_path / "o.sqlite")), client, clock, smtp, max_emails=3).run()
    assert [m["To"] for m in smtp.sent] == ["hi@sitecafe.in", "hi@mapcafe.in", "hi@searchcafe.in"]     # the archive one waits


def test_a_short_internet_drop_while_sending_waits_a_minute_and_sends_the_same_email_again(tmp_path):
    sess, client = sheet_with(LEADS)
    drops = [1, 1, 1, 1]                       # the next 4 tries fail (2 tries per send: 2 sends fail)

    def fail(msg):
        if drops:
            drops.pop()
            return OSError("Network is unreachable")
    smtp, clock = SmtpWorld(fail=fail), Clock(ts(2026, 10, 14, 11))
    code, s = runner(cfg_with(), OutreachStore(str(tmp_path / "o.sqlite")), client, clock, smtp, max_emails=2).run()
    assert code == 0 and len(smtp.sent) == 2 and clock.slept.count(60) == 2
    assert not any("could not reach Gmail" in n for n in s["notes"])
    # a longer outage: 5 tries a minute apart, then the rest is left for the next run (nothing lost)
    sess, client = sheet_with(LEADS)
    smtp, clock = SmtpWorld(fail=lambda msg: OSError("Network is unreachable")), Clock(ts(2026, 10, 14, 11))
    store = OutreachStore(str(tmp_path / "o2.sqlite"))
    code, s = runner(cfg_with(), store, client, clock, smtp, max_emails=2).run()
    assert code == 2 and smtp.sent == [] and clock.slept.count(60) == 5
    assert any("could not reach Gmail" in n for n in s["notes"]) and status_of(sess, "key3") == "New"


def bounce_cfg(**email):
    return plan_cfg(plan=[[1, 40]], max_per_run=10, pause_min_sends=5, pause_min_bounces=3, pause_bounce_rate=0.05,
                    max_bounces_per_day=50, bounce_pause_hours=12, **email)


def test_too_many_bounces_pause_sending_12_hours_then_it_starts_afresh(tmp_path):
    def fail(msg):
        if msg["To"].startswith("gone"):
            return smtplib.SMTPRecipientsRefused({msg["To"]: (550, b"5.1.1 The email account does not exist")})
    leads = [lead(i, f"Gone {i}", email=f"gone@gone{i}.in", priority="High") for i in range(1, 4)] + \
        [lead(i, f"Cafe {i}", email=f"hello@cafe{i}.in", priority="Medium") for i in range(4, 30)]
    sess, client = sheet_with(leads)
    smtp, clock = SmtpWorld(fail=fail), Clock(ts(2026, 10, 14, 11))
    store = OutreachStore(str(tmp_path / "o.sqlite"))
    code, s = runner(bounce_cfg(), store, client, clock, smtp, max_emails=6).run()
    assert code == 2 and any("SENDING PAUSED until" in n for n in s["notes"])          # 3 of 6 bounced
    until = float(store.get("paused_until"))
    assert until - clock.t == 12 * 3600 and float(store.get("bounce_window_from")) == until
    clock.t = until - 600
    sent = len(smtp.sent)
    runner(bounce_cfg(), store, client, clock, smtp, max_emails=3).run()
    assert len(smtp.sent) == sent                                                       # still paused
    clock.t = until + 60                                                                # after the pause: a fresh start,
    code, s = runner(bounce_cfg(), store, client, clock, smtp, max_emails=3).run()      # not stopped by the old bounces
    assert code == 0 and len(smtp.sent) == sent + 3 and float(store.get("paused_until")) == until


def test_two_bounces_alone_never_pause_and_an_old_two_day_bounce_pause_is_lifted(tmp_path):
    def fail(msg):
        if msg["To"].startswith("gone"):
            return smtplib.SMTPRecipientsRefused({msg["To"]: (550, b"5.1.1 The email account does not exist")})
    leads = [lead(i, f"Gone {i}", email=f"gone@gone{i}.in", priority="High") for i in range(1, 3)] + \
        [lead(i, f"Cafe {i}", email=f"hello@cafe{i}.in", priority="Medium") for i in range(3, 30)]
    sess, client = sheet_with(leads)
    smtp, clock = SmtpWorld(fail=fail), Clock(ts(2026, 10, 14, 11))
    store = OutreachStore(str(tmp_path / "o.sqlite"))
    code, s = runner(bounce_cfg(), store, client, clock, smtp, max_emails=5).run()      # 2 of 5 bounced: 40%, but only 2
    assert not float(store.get("paused_until", 0) or 0) and len(smtp.sent) == 3
    old = OutreachStore(str(tmp_path / "old.sqlite"))                                   # paused by the version before
    old.set("paused_until", ts(2026, 10, 16, 0, 5))
    old.set("pause_reason", "bounce rate 7/61 in 7 days is too high - check the e-mail addresses")
    smtp, start = SmtpWorld(), clock.t
    code, s = runner(bounce_cfg(), old, sheet_with(plan_leads(5))[1], clock, smtp, max_emails=2).run()
    assert len(smtp.sent) == 2 and any("lifted" in n for n in s["notes"])
    assert float(old.get("bounce_window_from")) == start and not float(old.get("paused_until"))


def test_a_business_waiting_in_the_whatsapp_queue_is_not_emailed_on_top(tmp_path):
    leads = [lead(1, "Leaf Cafe", email="hello@leafcafe.in", priority="High"),
             lead(2, "Brew Corner", email="hi@brewcorner.in", priority="High")]
    sess, client = sheet_with(leads)
    smtp, clock = SmtpWorld(), Clock(ts(2026, 10, 14, 11))
    store, other = OutreachStore(str(tmp_path / "o.sqlite")), OutreachStore(str(tmp_path / "o2.sqlite"))
    # queued for WhatsApp before the e-mail hunt found its address: Leaf Cafe here, Brew Corner in the other account
    store.conn.execute("INSERT INTO wa(phone,lead_key,lead_id,business,reason,queued_day,result,updated_at) "
                       "VALUES('+919830011111','key1','RQ-00001','Leaf Cafe','mobile','2026-10-13','',0)")
    other.conn.execute("INSERT INTO wa(phone,lead_key,lead_id,business,reason,queued_day,result,updated_at) "
                       "VALUES('+919830022222','key2','RQ-00002','Brew Corner','mobile','2026-10-13','',0)")
    runner(cfg_with(), store, client, clock, smtp, max_emails=2, also_stores=[str(tmp_path / "o2.sqlite")]).run()
    assert smtp.sent == []
    other.conn.execute("UPDATE wa SET result='sent'")          # sent from account 1's queue: account 2 never e-mails it
    store.conn.execute("UPDATE wa SET result='not_on_whatsapp'")                          # not on WhatsApp after all
    clock.t = ts(2026, 10, 14, 12)
    runner(cfg_with(), store, client, clock, smtp, max_emails=2, also_stores=[str(tmp_path / "o2.sqlite")]).run()
    assert [m["To"] for m in smtp.sent] == ["hello@leafcafe.in"]


def india_day(tmp_path, bounce_every: int):
    """One Gmail account with India's real e-mail settings, past hour 72 of the plan, an hourly run for 24 hours;
    every bounce_every-th address does not exist."""
    from leadgen.config import load_config
    from leadgen.util import jdump

    india = load_config("config/in/outreach.toml")["outreach"]["email"]

    def fail(msg):
        if int(msg["To"].split("@cafe")[1].split(".")[0]) % bounce_every == 0:
            return smtplib.SMTPRecipientsRefused({msg["To"]: (550, b"5.1.1 The email account does not exist")})
    sess, client = sheet_with([lead(i, f"Cafe {i}", email=f"hello@cafe{i}.in", priority="High") for i in range(1, 700)])
    cfg = cfg_with()
    cfg["outreach"]["email"].update({k: v for k, v in india.items() if k not in ("subjects", "first", "follow_ups", "footer")})
    store = OutreachStore(str(tmp_path / f"day{bounce_every}.sqlite"))
    start = ts(2026, 10, 16, 0, 5)
    store.set("plan_started", start - 100 * 3600)
    store.set("plan_sig", jdump([india["plan"], india.get("plan_then") or []]))
    store.set("sender_address", "me@gmail.com")                 # an account the robot knows, sending all along
    store.set("slow_start", False)
    smtp, clock = SmtpWorld(fail=fail), Clock(start)
    for h in range(24):
        clock.t = start + h * 3600
        runner(cfg, store, client, clock, smtp).run()
    return store.scalar("SELECT COUNT(*) FROM sends WHERE status IN ('sent','invalid')", (), 0), store


def test_india_settings_send_100_a_day_per_account_at_9_percent_bounces_but_stop_a_bad_batch(tmp_path):
    sent, store = india_day(tmp_path, 11)                       # ~9% bounce, as on 15 October 2026
    assert sent == 100 and not float(store.get("paused_until", 0) or 0)     # 22-23 Dec 2026: 100 a day
    sent, store = india_day(tmp_path, 3)                        # a third of the addresses dead
    # the bounce brake (60 e-mails at least, 12%) stops a bad batch long before the day's 100
    assert sent < 100 and float(store.get("paused_until", 0) or 0)


def test_a_bounce_pause_the_brake_would_not_make_now_is_lifted_and_a_real_one_stays(tmp_path):
    sess, client = sheet_with(plan_leads(5))
    smtp, clock = SmtpWorld(), Clock(ts(2026, 10, 16, 2))
    cfg = lambda: plan_cfg(plan=[[1, 40]], pause_bounce_rate=0.12, pause_min_sends=60, pause_min_bounces=8)  # noqa: E731
    store = OutreachStore(str(tmp_path / "o.sqlite"))
    store.set("paused_until", ts(2026, 10, 16, 8, 55))                     # paused at 5% by the version before
    store.set("pause_reason", "bounce rate 8/113 is too high - check the e-mail addresses")
    store.set("bounce_window_from", ts(2026, 10, 16, 8, 55))
    code, s = runner(cfg(), store, client, clock, smtp, max_emails=2).run()
    assert len(smtp.sent) == 2 and any("lifted" in n for n in s["notes"])
    real = OutreachStore(str(tmp_path / "real.sqlite"))
    real.set("paused_until", ts(2026, 10, 16, 8, 55))                      # 20% of 100: the brake now too
    real.set("pause_reason", "bounce rate 20/100 is too high - check the e-mail addresses")
    real.set("bounce_window_from", ts(2026, 10, 16, 8, 55))
    smtp2 = SmtpWorld()
    runner(cfg(), real, sheet_with(plan_leads(5))[1], clock, smtp2, max_emails=2).run()
    assert smtp2.sent == [] and float(real.get("paused_until")) > clock.t


def test_whatsapp_warm_up_counts_the_day_a_message_was_sent_not_the_days_its_result_changed(tmp_path):
    leads = [lead(i, f"Shop {i}", whatsapp=f"+91 98300 000{i:02d}", priority="High") for i in range(1, 40)]
    sess, client = sheet_with(leads)
    smtp, clock = SmtpWorld(), Clock(ts(2026, 10, 14, 11))
    store = OutreachStore(str(tmp_path / "o.sqlite"))
    cfg = cfg_with()
    cfg["outreach"]["whatsapp"].update(start_per_day=2, step=1, step_every_days=1, max_per_day=10, max_waiting_days=1)
    run = lambda: runner(cfg, store, client, clock, smtp, live=False).run()  # noqa: E731
    run()
    rows = sess.tabs["WhatsApp Queue"]["rows"]
    col = rows[0].index("Result")
    rows[1][col] = rows[2][col] = "Sent"                                  # both sent on the 14th
    clock.t = ts(2026, 10, 14, 15)
    run()
    for day, result in ((15, "Replied"), (16, "Interested")):              # later only the results change
        rows[1][col] = result
        clock.t = ts(2026, 10, day, 15)
        run()
        for r in rows[3:]:
            if r[col] == "":
                r[col] = "Skip"                                              # nothing else sent on those days
    assert store.scalar("SELECT COUNT(*) FROM wa_sent", (), 0) == 2
    assert runner(cfg, store, client, clock, smtp, live=False)._wa_cap("2026-10-17") == 3     # one day sent: +1


def test_a_queued_message_without_a_result_for_two_weeks_no_longer_holds_the_business_back(tmp_path):
    leads = [lead(1, "Leaf Cafe", email="hello@leafcafe.in", priority="High")]
    sess, client = sheet_with(leads)
    smtp, clock = SmtpWorld(), Clock(ts(2026, 10, 30, 11))
    store = OutreachStore(str(tmp_path / "o.sqlite"))
    store.conn.execute("INSERT INTO wa(phone,lead_key,lead_id,business,reason,queued_day,result,updated_at) "
                       "VALUES('+919830011111','key1','RQ-00001','Leaf Cafe','mobile','2026-10-10','',0)")  # row deleted
    runner(cfg_with(), store, client, clock, smtp, max_emails=1).run()
    assert [m["To"] for m in smtp.sent] == ["hello@leafcafe.in"]


def test_waiting_whatsapp_rows_in_the_sheet_lose_the_old_price_line_once(tmp_path):
    from urllib.parse import unquote

    from leadgen.outreach import wa_queue
    from leadgen.outreach.whatsapp import wa_link

    sess, client = sheet_with([])
    old = "Hello team,\n\nIt's a one-time price from ₹3,000, no monthly fees. I've attached a two-page overview (PDF)."
    row = lambda result: ["2026-10-14", "RQ-1", "Leaf Cafe", "", "", "+91 98300 11111", "", old,  # noqa: E731
                          wa_link("+919830011111", old), result, "k1"]
    sess.tabs["WhatsApp Queue"] = {"id": 3, "rows": [wa_queue.COLS, row(""), row("Sent")]}
    cfg = cfg_with()
    cfg["outreach"]["offer"] = "We also track your new Google reviews every month."
    store = OutreachStore(str(tmp_path / "o.sqlite"))
    code, s = runner(cfg, store, client, Clock(ts(2026, 10, 16, 11)), SmtpWorld(), max_emails=0).run()
    rows = sess.tabs["WhatsApp Queue"]["rows"]
    assert "₹" not in rows[1][7] and "every month. I've attached" in rows[1][7]
    assert "₹" not in unquote(rows[1][8]) and rows[1][8].startswith("https://wa.me/919830011111?text=")
    assert rows[2][7] == old                                               # one already sent: left as it was
    assert any("without the old price line" in n for n in s["notes"]) and store.get("wa_prices_dropped")


def test_machine_replies_are_not_counted_as_people_but_a_polite_person_still_is():
    from leadgen.outreach.classify import classify_reply, looks_automatic

    machine = ["How was your experience? Your opinion matters. Rate us with one tap. https://api.flowcall.co/csat",
               "Dear Valued Guest, Namaste! Thank you for writing to ITC Hotels Guest Contact Centre. We acknowledge the "
               "receipt of your email. We are processing it and shall revert",
               "Thank you for contacting us. Our customer care team will get back to you shortly.",
               "Your ticket number 48213 has been created."]
    for text in machine:
        assert classify_reply("Re: quick idea", text) == "auto" and looks_automatic(text), text
    people = {"Yes please send the preview": "positive", "What are your rates?": "positive",
              "Thank you for your email, we are interested, please call me": "positive",
              "Thank you for your email. Not interested.": "negative", "How much does it cost? Who are you?": "other",
              "": "other"}
    for text, kind in people.items():
        assert classify_reply("Re: quick idea", text) == kind and not looks_automatic(text), text
    assert classify_reply("Re: x", "Sure, call me", {"from": "Bot <noreply@cafe.in>"}) == "auto"
    assert classify_reply("Re: x", "Sure, call me", {"x-freshdesk-ticket": "1"}) == "auto"
    assert classify_reply("Re: x", "Sure, call me", {"from": "Ravi <ravi@cafe.in>"}) == "positive"


def test_the_spam_test_sends_the_real_first_email_only_to_the_test_addresses_and_records_nothing(tmp_path):
    sess, client = sheet_with(LEADS)
    smtp, clock = SmtpWorld(), Clock(ts(2026, 11, 8, 11))
    store = OutreachStore(str(tmp_path / "o.sqlite"))
    pdf = tmp_path / "p.pdf"
    pdf.write_bytes(b"%PDF-1.4 two pages")
    code, s = runner(cfg_with(), store, client, clock, smtp, attach=str(pdf),
                     test_to=["me@gmail.com", "check-123@srv1.mail-tester.com"]).run()
    assert code == 0 and [m["To"] for m in smtp.sent] == ["me@gmail.com", "check-123@srv1.mail-tester.com"]
    first = smtp.sent[0]
    assert first["Subject"] and any(p.get_filename() for p in first.iter_attachments())     # the PDF too
    assert store.scalar("SELECT COUNT(*) FROM sends", (), 0) == 0 and store.scalar("SELECT COUNT(*) FROM threads", (), 0) == 0
    assert all(r["Status"] == "New" for r in tab(sess, "Leads") if r["Key"] in ("key1", "key2", "key3"))
    assert sum("test e-mail to" in n for n in s["notes"]) == 2


def test_india_searches_every_kind_of_business_that_buys_ads_but_not_clinics():
    from leadgen.config import load_config

    on = {c["key"] for c in load_config("config/in/bengaluru.toml")["categories"] if c.get("enabled", True)}
    assert {"restaurant", "cafe", "bar", "salon", "gym", "bakery", "hotel", "education", "realestate", "home",
            "fashion", "events", "retail", "auto", "pets", "entertainment"} <= on
    assert not on & {"dental", "health"}                                   # the medical clinic robot's
    us = {c["key"] for c in load_config("config/us/austin.toml")["categories"] if c.get("enabled", True)}
    assert not us & {"education", "realestate", "home", "fashion", "events"}  # the US campaigns as before


def test_after_gmails_daily_limit_an_account_stays_a_fifth_below_it_and_grows_back_slowly(tmp_path):
    from leadgen.outreach.plan import own_cap

    sent_ok = []

    def fail(msg):
        if len(sent_ok) >= 24:                     # Gmail lets this new account send 24 a day (das.ravik008, Dec 2026)
            return smtplib.SMTPDataError(550, b"5.4.5 Daily user sending limit exceeded.")
        sent_ok.append(msg["To"])
    sess, client = sheet_with(plan_leads(80))
    smtp, clock = SmtpWorld(fail=fail), Clock(ts(2026, 12, 3, 10))
    store = OutreachStore(str(tmp_path / "o.sqlite"))
    runner(plan_cfg(plan=[[1, 60]], max_per_24h=100, max_per_run=50), store, client, clock, smtp).run()
    assert len(sent_ok) == 24 and store.get("gmail_cap") == 19 and float(store.get("paused_until")) > clock.t
    assert own_cap(100, 19, clock.t, clock.t) == 19 and own_cap(100, 19, clock.t, clock.t + 3 * 86400) == 25
    assert own_cap(100, 0, 0, clock.t) == 100 and own_cap(20, 19, clock.t, clock.t + 9 * 86400) == 20
    # the next day, after the pause: never more than Gmail's share again
    sent_ok.clear()
    clock.t = ts(2026, 12, 4, 10, 30)
    runner(plan_cfg(plan=[[1, 60]], max_per_24h=100, max_per_run=50), store, client, clock, smtp).run()
    assert 0 < len(sent_ok) <= 21 and float(store.get("paused_until") or 0) < clock.t      # 19 + 2 a day: no new pause


def test_a_companys_desk_passing_our_mail_on_is_not_a_yes():
    from leadgen.outreach.classify import classify_reply

    cartier = ("Dear Mr. Aurenflow, Thank you for your interest in Maison Cartier and for sharing your proposal with us. "
               "We want to assure you that your proposal has been carefully forwarded to the relevant department for "
               "their thorough review. Should it align with the current priorities, they will be in touch with you.")
    nestle = ("Thank you for contacting us. We have forwarded your request to our concerned department. In case the "
              "team is interested to participate, they will get in touch with you.")
    assert classify_reply("Re: x", cartier) == "auto" and classify_reply("Re: x", nestle) == "auto"
    assert classify_reply("Re: x", "Yes, send the details. I have forwarded it to our marketing team too.") == "positive"


def test_an_account_paused_for_gmails_limit_before_learns_its_share_from_that_pause(tmp_path):
    sess, client = sheet_with(plan_leads(40))
    clock = Clock(ts(2026, 12, 5, 19))
    store = OutreachStore(str(tmp_path / "o.sqlite"))
    for k in range(24):                                 # 24 sent today, then Gmail's limit (the version before)
        store.conn.execute("INSERT INTO sends(email,lead_key,step,sent_at,day,status) VALUES(?,?,1,?,'d','sent')",
                           (f"x{k}@y.in", f"x{k}", clock.t - 8 * 3600))
    store.conn.commit()
    store.set("paused_until", ts(2026, 12, 6, 0, 5))
    store.set("pause_reason", "Gmail said: 550 5.4.5 Daily user sending limit exceeded.")
    runner(plan_cfg(), store, client, clock, SmtpWorld()).run()
    assert store.get("gmail_cap") == 19


# ------------------------------------------------------------------ the relaunch (Ravik, 11 December 2026)
def india_cfg():
    from leadgen.config import load_config

    cfg = load_config("config/in/outreach.toml")
    cfg["sheets"]["leads_tab"] = "Leads"
    cfg["outreach"]["sender"].update(name="Ravik", phone="+91 90000 00000")      # a dummy number
    cfg["outreach"]["email"]["plan"] = [[1, 50]]                                   # all in one run (not 4 an hour)
    return cfg


def india_store(tmp_path, name="o.sqlite"):
    store = OutreachStore(str(tmp_path / name))
    store.set("slow_start", False)                                        # an account sending for weeks already
    return store


def test_the_first_e_mail_is_short_local_one_offer_and_has_no_pdf(tmp_path):
    """The relaunch's short words (11 Dec 2026); since 21 Dec 2026 (the owner) again WITHOUT the brochure."""
    from leadgen.outreach.mailer import body_text

    leads = [lead(1, "Cult Gym", email="hi@cultgym.in", category="Gym / Fitness studio", priority="High"),
             lead(2, "Leaf Cafe", email="hi@leafcafe.in", category="Cafe", priority="High"),
             lead(3, "Step Up Dance Academy", email="hi@stepup.in", category="Coaching / Classes / School",
                  priority="High")]
    sess, client = sheet_with(leads)
    pdf = tmp_path / "pitch-in.pdf"
    pdf.write_bytes(b"%PDF-1.4 india")
    smtp = SmtpWorld()
    runner(india_cfg(), india_store(tmp_path), client, Clock(ts(2026, 12, 12, 11)), smtp, max_emails=3,
           attach=[str(pdf)]).run()
    assert len(smtp.sent) == 3
    for m in smtp.sent:
        text = body_text(m)
        assert list(m.iter_attachments()) == []                                  # no PDF on the first e-mail
        assert len(text.split()) < 100, len(text.split())                       # still short, footer included
        assert "Shall I send the 3-page overview?" in text and "Salt Lake" in text
        assert "{" not in text and "₹" not in text and "attached" not in text
    by = {m["To"]: m for m in smtp.sent}
    assert "new members" in body_text(by["hi@cultgym.in"]) and "new guests" in body_text(by["hi@leafcafe.in"])
    assert by["hi@cultgym.in"]["Subject"] in ("new members for Cult Gym", "a quick question about Cult Gym",
                                              "Cult Gym: more enquiries")


def test_three_e_mails_in_all_on_day_4_and_day_9_each_with_one_new_fact(tmp_path):
    from leadgen.outreach.mailer import body_text

    sess, client = sheet_with([lead(1, "Leaf Cafe", email="hi@leafcafe.in", category="Cafe", priority="High")])
    smtp, clock, store = SmtpWorld(), Clock(ts(2026, 12, 12, 11)), india_store(tmp_path)
    run = lambda: runner(india_cfg(), store, client, clock, smtp).run()  # noqa: E731
    run()
    for day in (13, 14, 15):                                     # nothing before day 4
        clock.t = ts(2026, 12, day, 11)
        run()
    assert len(smtp.sent) == 1
    clock.t = ts(2026, 12, 16, 11, 30)
    run()
    clock.t = ts(2026, 12, 21, 11, 30)
    run()
    clock.t = ts(2026, 12, 30, 11)
    run()
    assert [m["Subject"].startswith("Re:") for m in smtp.sent] == [False, True, True]     # 3 in all
    second, third = body_text(smtp.sent[1]), body_text(smtp.sent[2])
    assert "one number:" in second and "past guests" in second and "Shall I send the 3-page overview?" in second
    assert "You approve every ad and every message" in third and "I won't write again" in third


def test_lead_fit_no_chains_brands_suppliers_or_helpdesks_named_owner_first_kolkata_first(tmp_path):
    leads = [lead(1, "Starbucks Park Street", email="ps@starbucks.in", priority="High"),       # a chain
             lead(2, "Cartier Delhi", email="desk@cartier.com", priority="High"),             # a big brand
             lead(3, "DJ Agro Foods India", email="dj@djagro.in", priority="High"),          # a supplier
             lead(4, "Thermoline Bakery Equipments", email="sales@thermoline.in", priority="High"),
             lead(5, "Spice Garden", email="support@spicegarden.in", priority="High"),       # only a helpdesk
             lead(6, "Brew Room", email="events@brewroom.in\nanita@brewroom.in", priority="High"),
             lead(7, "Tea House", email="hello@teahouse.in", priority="High"),
             lead(8, "Pasta Place", email="info@pastaplace.in", priority="High", person="Rahul Sen (Owner)")]
    leads[6]["Lead ID"] = "BLR-00007"                       # Bengaluru
    for x in (leads[5], leads[7]):
        x["Lead ID"] = x["Lead ID"].replace("RQ-", "KOL-")  # Kolkata
    sess, client = sheet_with(leads)
    smtp = SmtpWorld()
    code, s = runner(india_cfg(), india_store(tmp_path), client, Clock(ts(2026, 12, 12, 11)), smtp, max_emails=8).run()
    assert [m["To"] for m in smtp.sent] == ["info@pastaplace.in", "anita@brewroom.in", "hello@teahouse.in"]
    assert s["not_a_fit"] == 4                              # Starbucks, Cartier, DJ Agro, Thermoline


def test_a_yes_gets_the_2_page_overview_once_and_a_machine_does_not(tmp_path):
    sess, client = sheet_with([lead(1, "Leaf Cafe", email="hi@leafcafe.in", priority="High"),
                               lead(2, "Brew Corner", email="hi@brewcorner.in", priority="High")])
    pdf = tmp_path / "pitch-in.pdf"
    pdf.write_bytes(b"%PDF-1.4 india")
    smtp, imap, clock, store = SmtpWorld(), ImapWorld(), Clock(ts(2026, 12, 12, 11)), india_store(tmp_path)
    run = lambda: runner(india_cfg(), store, client, clock, smtp, imap, attach=[str(pdf)]).run()  # noqa: E731
    run()
    first = {m["To"]: m for m in smtp.sent}
    imap.add(mail("hi@leafcafe.in", "me@gmail.com", "Re: " + first["hi@leafcafe.in"]["Subject"], "Yes, please send it.",
                  in_reply_to=first["hi@leafcafe.in"]["Message-ID"]))
    imap.add(mail("hi@brewcorner.in", "me@gmail.com", "Re: x",
                  "Dear Sir, Thank you for contacting Brew Corner. We have received your request; our team will get "
                  "back to you. Case number 4471.", in_reply_to=first["hi@brewcorner.in"]["Message-ID"]))
    clock.t = ts(2026, 12, 12, 13)
    code, s = run()
    leaf = smtp.to("hi@leafcafe.in")
    from leadgen.outreach.mailer import body_text

    assert len(leaf) == 2 and leaf[1]["Subject"].startswith("Re:") and "3-page overview (PDF, attached)" in body_text(leaf[1])
    assert leaf[1]["In-Reply-To"] == first["hi@leafcafe.in"]["Message-ID"]
    assert [a.get_filename() for a in leaf[1].iter_attachments()] == ["Aurenflow-overview.pdf"]
    reply = body_text(leaf[1])                         # it closes on a call (Ravik, 19 Dec 2026)
    assert "for Leaf Cafe" in reply and "quick 5-minute call" in reply and "short Google Meet" in reply
    phone = india_cfg()["outreach"]["sender"]["phone"]
    assert phone and f"call or WhatsApp me on {phone}" in reply
    assert len(smtp.to("hi@brewcorner.in")) == 1 and s["positive"] == 1 and s["other"] == 0       # the desk: automatic
    clock.t = ts(2026, 12, 12, 15)
    run()
    assert len(smtp.to("hi@leafcafe.in")) == 2                                                   # once only


def test_a_reply_within_2_minutes_is_a_machines(tmp_path):
    from email.utils import format_datetime
    from datetime import datetime, timezone

    sess, client = sheet_with([lead(1, "Leaf Cafe", email="hi@leafcafe.in", priority="High")])
    smtp, imap, clock, store = SmtpWorld(), ImapWorld(), Clock(ts(2026, 12, 12, 11)), india_store(tmp_path)
    runner(india_cfg(), store, client, clock, smtp, imap).run()
    sent_at = store.thread("hi@leafcafe.in")["last_sent"]
    quick = format_datetime(datetime.fromtimestamp(sent_at + 50, timezone.utc))
    imap.add(mail("hi@leafcafe.in", "me@gmail.com", "Re: x", "Yes thanks", in_reply_to=smtp.sent[0]["Message-ID"],
                  extra={"Date": quick}))
    clock.t = ts(2026, 12, 12, 12)
    code, s = runner(india_cfg(), store, client, clock, smtp, imap).run()
    assert s["positive"] == 0 and store.thread("hi@leafcafe.in")["stage"] == "active"


def test_desk_answers_are_automatic_and_bounces_say_why():
    from leadgen.outreach.classify import bounce_reason, classify_reply

    for text in ("Thank you for contacting us. We will get back to you.", "We have received your request.",
                 "Your case number is 88213."):
        assert classify_reply("Re: x", text) == "auto", text
    assert classify_reply("Re: x", "Yes, send it over. Anita") == "positive"
    assert bounce_reason("550 5.7.1 Message rejected as spam by Content Filtering") == "blocked"
    assert bounce_reason("550 5.1.1 The email account that you tried to reach does not exist") == "not_found"
    assert bounce_reason("Delivery delayed") == "other"


def test_the_laptops_ai_adds_a_suggested_answer_to_the_owners_alert(tmp_path, monkeypatch):
    from leadgen.outreach import localai

    asked = []
    monkeypatch.setattr(localai, "enabled", lambda: True)
    monkeypatch.setattr(localai, "reply_help", lambda **kw: asked.append(kw) or
                        {"reads_as": "interested", "summary": "Wants the price list.", "suggested": "Hi Asha, gladly.\n\nRavi"})
    sess, client = sheet_with(LEADS[:1])
    smtp, imap, clock = SmtpWorld(), ImapWorld(), Clock(ts(2026, 10, 14, 18))
    store = OutreachStore(str(tmp_path / "o.sqlite"))
    runner(cfg_with(), store, client, clock, smtp, imap).run()
    first = smtp.sent[0]
    imap.add(mail("Asha <hello@leafcafe.in>", "me@gmail.com", "Re: " + first["Subject"],
                  "Yes please send the price list.", in_reply_to=first["Message-ID"]))
    clock.t = ts(2026, 10, 15, 11)
    code, s = runner(cfg_with(), store, client, clock, smtp, imap).run()
    assert s["positive"] == 1 and status_of(sess, "key1") == "Interested - call now"   # the robot's decision stands
    text = smtp.to("owner@example.com")[0].get_content()
    assert "The laptop's AI reads this as: interested - Wants the price list." in text and "Hi Asha, gladly." in text
    assert asked[0]["their_text"].startswith("Yes please") and "price" in asked[0]["rules"]


def test_the_follow_ups_carry_the_brochure_the_first_e_mail_does_not(tmp_path):
    """The owner (21 Dec 2026): no PDF on the first e-mail; the v5 brochure on the follow-ups, which say so."""
    from leadgen.outreach.mailer import body_text

    sess, client = sheet_with([lead(1, "Leaf Cafe", email="hi@leafcafe.in", category="Cafe", priority="High")])
    pdf = tmp_path / "Aurenflow-Business-Ads-v5.pdf"
    pdf.write_bytes(b"%PDF-1.4 v5")
    smtp, clock, store = SmtpWorld(), Clock(ts(2026, 12, 12, 11)), india_store(tmp_path)
    run = lambda: runner(india_cfg(), store, client, clock, smtp, attach=[str(pdf)]).run()  # noqa: E731
    for t in (ts(2026, 12, 12, 11), ts(2026, 12, 16, 11, 30), ts(2026, 12, 21, 11, 30)):
        clock.t = t
        run()
    assert len(smtp.sent) == 3
    assert list(smtp.sent[0].iter_attachments()) == []
    for m in smtp.sent[1:]:
        assert [(a.get_filename(), a.get_content()) for a in m.iter_attachments()] == [("Aurenflow-overview.pdf",
                                                                                      b"%PDF-1.4 v5")]
        text = body_text(m)
        assert "Shall I send" not in text and "I'll send the" not in text and "attached" in text, text


def test_follow_ups_owed_take_the_daily_limit_before_new_businesses(tmp_path):
    """The owner (21 Dec 2026): every business gets its follow-up 3 to 5 days later. With more follow-ups owed in
    the next days than the account's limit allows, no new business is started; the due ones go out first."""
    from leadgen.outreach import engine as E

    leads = [lead(i, f"Cafe {i}", email=f"hi@cafe{i}.in", category="Cafe", priority="High") for i in range(1, 6)]
    sess, client = sheet_with(leads)
    clock, store, smtp = Clock(ts(2026, 12, 14, 11)), india_store(tmp_path), SmtpWorld()
    for i in range(700):
        store.conn.execute("INSERT INTO threads(email, lead_key, stage, step, first_sent, last_sent, next_due, "
                           "updated_at) VALUES(?,?,?,?,?,?,?,?)",
                           (f"owed{i}@shop{i}.in", f"k{i}", "active", 1, clock() - 2 * 86400, clock() - 2 * 86400,
                            clock() + 86400 * (1 + i % 3), clock()))
    store.conn.commit()
    runner(india_cfg(), store, client, clock, smtp).run()
    # nothing due today: today's places go to new businesses (owner, 23 Dec 2026), the owed ones keep their days
    assert smtp.sent and all(m["To"].startswith("hi@cafe") for m in smtp.sent)
    # follow-ups due by the end of today keep their places: no new business takes them
    store2, smtp2 = india_store(tmp_path / "b"), SmtpWorld()
    for i in range(300):
        store2.conn.execute("INSERT INTO threads(email, lead_key, stage, step, first_sent, last_sent, next_due, "
                            "updated_at, subject) VALUES(?,?,?,?,?,?,?,?,?)",
                            (f"today{i}@shop{i}.in", f"t{i}", "active", 1, clock() - 4 * 86400, clock() - 4 * 86400,
                             clock() + 3600 * (3 + i % 5), clock(), "hello"))
    store2.conn.commit()
    runner(india_cfg(), store2, client, clock, smtp2).run()
    assert not any(m["To"].startswith("hi@cafe") for m in smtp2.sent)
    now = 1000.0 * 86400
    late = {"step": 1, "first_sent": now - 9 * 86400, "next_due": now - 5 * 86400}
    fresh = {"step": 1, "first_sent": now - 4 * 86400, "next_due": now - 1}
    second = {"step": 2, "first_sent": now - 9 * 86400, "next_due": now - 6 * 86400}
    assert sorted([second, late, fresh], key=lambda t: E._follow_up_rank(t, now)) == [fresh, late, second]


# -- network drops while sending (night hardening, 20 Dec 2026) ------------------------------------
class PhasedSmtpWorld(SmtpWorld):
    """Like smtplib: send_message goes through MAIL, RCPT and then DATA (the e-mail itself); `drop` names the step
    whose next call loses the connection."""
    def __init__(self, drop=None):
        super().__init__()
        self.drop = list(drop or [])
        self.data_calls = 0
        self.connections = 0

    def factory(self, host, port, timeout=None):
        world = self
        world.connections += 1
        conn = super().factory(host, port, timeout)

        def step(name):
            if world.drop and world.drop[0] == name:
                world.drop.pop(0)
                raise smtplib.SMTPServerDisconnected("Connection unexpectedly closed")

        def data(msg):
            world.data_calls += 1
            step("data")
            world.sent.append(msg)

        def send_message(msg):
            step("mail")
            conn.data(msg)            # smtplib calls self.data(...): the instance attribute
            return {}
        conn.data = data
        conn.send_message = send_message
        return conn


def _msg(to="a@b.in"):
    return build_message(sender_name="x", sender_addr="me@gmail.com", to=to, subject="s", body="b")


def test_a_drop_after_gmail_was_given_the_email_is_never_sent_again():
    world = PhasedSmtpWorld(drop=["data"])
    sender = GmailSender("me@gmail.com", "pw", smtp_factory=world.factory)
    res = sender.send(_msg())
    assert res.status == "unknown" and res.maybe_sent and not res.ok
    assert world.data_calls == 1 and world.connections == 1          # no second try, no new connection for it
    assert sender.send(_msg("c@d.in")).ok and world.connections == 2  # the next e-mail: a fresh connection


def test_a_stale_connection_before_the_email_went_reconnects_and_sends_once():
    world = PhasedSmtpWorld(drop=["mail"])
    sender = GmailSender("me@gmail.com", "pw", smtp_factory=world.factory)
    res = sender.send(_msg())
    assert res.ok and world.data_calls == 1 and world.connections == 2 and len(world.sent) == 1


def test_gmail_refusing_the_email_after_data_is_classified_not_retried():
    class Refuse(PhasedSmtpWorld):
        def factory(self, host, port, timeout=None):
            conn = super().factory(host, port, timeout)

            def data(msg):
                self.data_calls += 1
                raise smtplib.SMTPDataError(550, b"5.7.1 Our system has detected that this message is likely spam")
            conn.data = data
            return conn
    world = Refuse()
    sender = GmailSender("me@gmail.com", "pw", smtp_factory=world.factory)
    res = sender.send(_msg())
    assert res.status == "blocked" and world.data_calls == 1


def test_engine_records_an_unsure_send_as_sent_and_never_emails_that_business_twice(tmp_path):
    sess, client = sheet_with(LEADS)
    store = OutreachStore(str(tmp_path / "o.sqlite"))
    smtp, clock = PhasedSmtpWorld(drop=["data"]), Clock(ts(2026, 10, 14, 11))
    code, s = runner(cfg_with(), store, client, clock, smtp, max_emails=2).run()
    first = smtp.sent and smtp.sent[0]["To"]
    assert smtp.data_calls == 2 and len(smtp.sent) == 1 and clock.slept.count(60) == 0
    unsure = store.q("SELECT email, status, error FROM sends WHERE error IS NOT NULL")
    assert len(unsure) == 1 and unsure[0]["status"] == "sent" and "not sent again" in unsure[0]["error"]
    assert store.thread(unsure[0]["email"])["step"] == 1 and unsure[0]["email"] != first
    clock.t += 3600
    runner(cfg_with(), store, client, clock, smtp, max_emails=2).run()
    assert all(m["To"] != unsure[0]["email"] for m in smtp.sent)


class FlakyImapWorld(ImapWorld):
    """The connection to Gmail's inbox breaks `drops` times (at login) before it works."""
    def __init__(self, drops, exc=None):
        super().__init__()
        self.drops, self.exc, self.logins = drops, exc, 0

    def factory(self):
        conn = super().factory()
        world = self

        def login(u, p):
            world.logins += 1
            if world.drops:
                world.drops -= 1
                raise world.exc or imaplib.IMAP4.abort("socket error: EOF")
            return "OK", [b"ok"]
        conn.login = login
        return conn


def test_a_short_inbox_drop_is_read_again_so_an_opt_out_is_seen_before_the_follow_up(tmp_path):
    sess, client = sheet_with(LEADS[:1])
    smtp, imap, clock = SmtpWorld(), FlakyImapWorld(0), Clock(ts(2026, 10, 14, 18))
    store = OutreachStore(str(tmp_path / "o.sqlite"))

    def run():
        inbox = GmailInbox("me@gmail.com", "pw", imap_factory=imap.factory, sleep=clock.sleep)
        sender = GmailSender("me@gmail.com", "pw", smtp_factory=smtp.factory)
        return Outreach(cfg_with(), store, client=client, sender=sender, inbox=inbox, live=True, now_fn=clock,
                        sleep_fn=clock.sleep).run()
    run()
    imap.add(mail("hello@leafcafe.in", "me@gmail.com", "Re: x", "Not interested, please remove us."))
    imap.drops = 2                                     # DNS gone for a moment: the first two tries fail
    clock.t = ts(2026, 10, 17, 18)
    code, s = run()
    assert code == 0 and imap.logins == 4 and clock.slept[:2] == [5, 20]
    assert status_of(sess, "key1") == "Not interested (opted out)" and len(smtp.to("hello@leafcafe.in")) == 1


def test_inbox_gives_up_after_three_tries_and_never_retries_a_refused_login():
    slept = []
    imap = FlakyImapWorld(5, OSError(-3, "Temporary failure in name resolution"))
    inbox = GmailInbox("me@gmail.com", "pw", imap_factory=imap.factory, sleep=slept.append)
    with pytest.raises(OSError):
        inbox.scan(known_emails=set(), known_msgids={}, last_uid=1, uidvalidity="7")
    assert imap.logins == 3 and slept == [5, 20]
    imap = FlakyImapWorld(5, imaplib.IMAP4.error("[AUTHENTICATIONFAILED] Invalid credentials"))
    inbox = GmailInbox("me@gmail.com", "pw", imap_factory=imap.factory, sleep=slept.append)
    with pytest.raises(imaplib.IMAP4.error):
        inbox.scan(known_emails=set(), known_msgids={}, last_uid=1, uidvalidity="7")
    assert imap.logins == 1


def test_what_a_run_could_not_write_to_an_unreachable_sheet_is_written_by_the_next_run(tmp_path, monkeypatch):
    import leadgen.sheets as sheets_mod
    from helpers import _Resp

    monkeypatch.setattr(sheets_mod.time, "sleep", lambda s: None)
    sess, client = sheet_with(LEADS[:1])
    real = sess.request
    down = []

    def request(method, url, **kw):                  # Google answers reads, but every write fails (503) while down
        if down and method in ("POST", "PUT"):
            return _Resp(503, {"error": {"message": "The service is currently unavailable."}})
        return real(method, url, **kw)
    sess.request = request
    smtp, imap, clock = SmtpWorld(), ImapWorld(), Clock(ts(2026, 10, 14, 18))
    store = OutreachStore(str(tmp_path / "o.sqlite"))
    runner(cfg_with(), store, client, clock, smtp, imap).run()
    first = smtp.sent[0]
    imap.add(mail("Asha <hello@leafcafe.in>", "me@gmail.com", "Re: " + first["Subject"], "Yes please send it.",
                  in_reply_to=first["Message-ID"]))
    down.append(1)
    clock.t = ts(2026, 10, 15, 11)
    code, s = runner(cfg_with(), store, client, clock, smtp, imap).run()
    assert code == 2 and s["positive"] == 1 and any("while saving" in n for n in s["notes"])
    assert status_of(sess, "key1") == "Emailed" and not tab(sess, "Replies")
    assert store.get("sheet_pending")["replies"]
    down.clear()
    clock.t = ts(2026, 10, 15, 12)
    code, s = runner(cfg_with(), store, client, clock, smtp, imap).run()
    assert code == 0 and status_of(sess, "key1") == "Interested - call now"
    assert len(tab(sess, "Replies")) == 1 and len(tab(sess, "WhatsApp Queue")) == 1
    assert store.get("sheet_pending") == {}
    runner(cfg_with(), store, client, clock, smtp, imap).run()             # written once, not again
    assert len(tab(sess, "Replies")) == 1 and len(tab(sess, "WhatsApp Queue")) == 1


def test_an_address_whose_domain_takes_no_e_mail_is_dropped_before_the_first_e_mail(tmp_path):
    """The owner (21 Dec 2026): drop bad addresses before sending. A DNS lookup of the business's own domain only;
    free-mail addresses are not looked up, and an unknown answer (no internet) never drops an address."""
    class FakeMX:
        def __init__(self, answers):
            self.answers, self.asked = answers, []

        def has_mx(self, domain):
            self.asked.append(domain)
            return self.answers.get(domain)

    store = OutreachStore(str(tmp_path / "o.sqlite"))
    sess, client = sheet_with(LEADS)
    smtp = SmtpWorld()
    mx = FakeMX({"leafcafe.in": False, "royalbanquet.in": None})          # leafcafe.in: no mail server any more
    code, s = runner(cfg_with(), store, client, Clock(ts(2026, 10, 14, 11)), smtp, mx=mx, max_emails=3).run()
    to = sorted(m["To"] for m in smtp.sent)
    assert "hello@leafcafe.in" not in to and "info@leafcafe.in" not in to
    assert "events@royalbanquet.in" in to and "brew@gmail.com" in to       # unknown and free mail: sent as before
    assert "gmail.com" not in mx.asked
    assert s["no_mail_server"] >= 1 and store.suppressed("hello@leafcafe.in")


def test_an_account_close_to_the_bounce_brake_does_not_grow_past_its_best_day(tmp_path):
    """Owner, 22-23 Dec 2026: up to 100 a day "without getting banned". Bounces near the brake (80% of its rate) hold
    the account at its best recent day; a clean account follows the plan."""
    sess, client = sheet_with([])
    clock = Clock(ts(2026, 12, 23, 11))
    for bad_share, held in ((0.11, True), (0.02, False)):
        store = india_store(tmp_path, f"h{bad_share}.sqlite")
        for i in range(70):            # yesterday: 70 sent, some bounced ('invalid')
            status = "invalid" if i < int(70 * bad_share) else "sent"
            store.conn.execute("INSERT INTO sends(email,lead_key,step,sent_at,day,status) VALUES(?,?,?,?,?,?)",
                               (f"a{i}@x{i}.in", "k", 1, clock() - 86400 - i, "2026-12-22", status))
        store.conn.commit()
        o = runner(india_cfg(), store, client, clock, SmtpWorld())
        assert (o._health_cap() == 70) if held else (o._health_cap() is None)
