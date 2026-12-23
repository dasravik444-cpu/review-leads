"""One outreach run: read the sheet and the inbox, send today's e-mails, build the WhatsApp queue, write back.

Safe by default: dry-run (nothing is sent) until the owner switches to live. In live mode the daily
e-mail limit starts low and rises slowly (warm-up), e-mails go out only in business hours with random
gaps, every reply/bounce/opt-out stops the conversation, and sending pauses by itself when Gmail signals
a limit or too many addresses bounce."""
from __future__ import annotations

import copy
import math
import os
import random
import re
import sqlite3
import time
import zlib
from datetime import datetime, timedelta
from pathlib import Path

from .. import country
from ..enrich.phones import display_phone, parse_phone
from ..sheets import SheetsClient, SheetsError
from ..util import fmt_local, get_logger, jdump, local_now
from . import plan as sending_plan
from . import templates as T
from . import localai
from ..enrich.emails import ROLE_LOCALS
from ..quality import is_chain
from .classify import bounce_reason, snippet
from .inbox import GmailInbox
from ..enrich.emails import MXChecker
from .leads import (FREE_MAIL, STATUS_BOUNCED, STATUS_DONE, STATUS_EMAILED, STATUS_FOLLOWUP, STATUS_INTERESTED,
                    STATUS_LETTER_QUEUED, STATUS_LETTER_SENT, STATUS_OPTED_IN, STATUS_OPTED_OUT, STATUS_REPLIED,
                    STATUS_WHATSAPP, Lead, email_domain, read_leads)
from .mailer import GmailSender, body_text, build_message
from .sheet import OutreachSheet
from .whatsapp import LETTER_CODES, REASONS, ads_library_link, result_code, wa_link

log = get_logger("outreach")
DAY_NAMES = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
PRIORITY_RANK = {"high": 0, "medium": 1, "low": 2}
AUTO_REPLY_SECONDS = 120        # a "reply" within 2 minutes of our e-mail is a machine's (the relaunch, 11 Dec 2026)
PDF_REPLY = """{greeting}

Thank you! As you asked, here is the 3-page overview (PDF, attached). The most relevant answer for {business}, what we would do first and what it would change for you, is easiest to give on a quick 5-minute call. You can call or WhatsApp me on {sender_phone} whenever suits you, or if you are free, we can do a short Google Meet instead: just reply with a time.

{sender_first}
{footer}"""


def _skip_inbox(local: str, skip: list) -> bool:
    """[outreach.email] skip_inboxes: inboxes no owner reads ("support", "customer.service2" ...): the local part,
    without dots, dashes and digits at the end, is one of them."""
    core = re.sub(r"[._-]?\d+$", "", (local or "").lower()).replace(".", "").replace("-", "").replace("_", "")
    return any(core == re.sub(r"[._-]", "", str(x).lower()) for x in skip or [])


def _not_a_fit(name: str, words: list) -> bool:
    """[outreach.email] skip_name_words: a word in the business's name that says it is no local business that buys
    from us (suppliers, wholesalers, traders, franchises ...); a trailing * matches any ending."""
    low = (name or "").lower()
    for w in words or []:
        w = str(w).lower().strip()
        pat = re.escape(w[:-1]) + r"\w*" if w.endswith("*") else re.escape(w)
        if w and re.search(r"\b" + pat + r"\b", low):
            return True
    return False
REPLY_LABEL = {"positive": "Interested", "negative": "Not interested", "other": "Replied"}
# The laptop's AI (localai.py): what we sell and what a suggested reply must never say.
AI_OFFER = 'ad campaigns (Google, Facebook, Instagram, WhatsApp) and simple automations that bring a local business more customers'
AI_RULES = 'Never mention any price or amount of money and never promise results.'

NEXT_STEP = {"positive": "Send the free preview (WhatsApp link) and call them",
             "negative": "Removed - they will not be contacted again",
             "other": "Read the reply and answer it yourself"}
NO_REPLY_AFTER_DAYS = 5
WA_SENT = ("sent", "replied", "interested", "not_interested")      # WhatsApp results that mean it went out
WA_STALE_DAYS = 14        # a queued WhatsApp message with no result after this long no longer holds anything back
NETWORK_RETRIES, NETWORK_RETRY_S = 5, 60      # an e-mail Gmail could not be reached for: again after 1 minute, 5 times


def _minutes(hhmm: str) -> int:
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


def lead_lane(lead: Lead, n: int) -> int:
    """Which of n Gmail accounts e-mails this business (1..n). Fixed by its e-mail domain, so a business listed twice
    (one website) always lands with the same account; a free-mail address (gmail.com ...) by the address itself."""
    addr = (lead.emails or lead.unverified_emails or [lead.key])[0].lower()
    dom = email_domain(addr)
    key = addr if not dom or dom in FREE_MAIL else dom
    return zlib.crc32(key.encode("utf-8")) % n + 1


def _id_num(lead_id: str) -> int:
    digits = re.sub(r"\D", "", lead_id or "")
    return int(digits) if digits else 10**9


SAFE_PLAN = {"plan": [[24, 35]], "plan_then": [24, 35], "new_account_plan": [[48, 20], [48, 40], [48, 60]],
             "max_per_24h": 40}


def _edges(e: dict) -> tuple[str, str]:
    """The first and last minute of a sending day: edge_start/edge_end, else the window itself."""
    return str(e.get("edge_start") or e["window_start"]), str(e.get("edge_end") or e["window_end"])


def edge_weight(e: dict) -> float:
    """How much an hour around the window counts against one inside it, so that a whole day sends about core_share
    of its e-mails inside (0 = nothing around it)."""
    first, last = _edges(e)
    core = _minutes(e["window_end"]) - _minutes(e["window_start"])
    edge = (_minutes(e["window_start"]) - _minutes(first)) + (_minutes(last) - _minutes(e["window_end"]))
    share = float(e.get("core_share", 1.0))
    if share >= 1.0 or edge <= 0:
        return 0.0
    return (1 - share) / share * core / edge



FOLLOW_UP_WINDOW_DAYS = 5.5   # owner, 21 Dec 2026: the follow-up 3 to 5 days after the first e-mail


def _follow_up_rank(t, now: float) -> tuple:
    """Order of the due follow-ups: first follow-ups (step 1 so far) still inside the 5-day window, closing soonest
    first; then first follow-ups that are late; then the later follow-ups."""
    first = int(t["step"] or 1) == 1
    age = now - float(t["first_sent"] or now)
    in_window = first and age <= FOLLOW_UP_WINDOW_DAYS * 86400
    return (0 if in_window else 1 if first else 2, -age if in_window else float(t["next_due"] or 0))


class Outreach:
    def __init__(self, cfg, store, *, client=None, sender=None, inbox=None, live: bool | None = None,
                 max_emails: int | None = None, now_fn=time.time, sleep_fn=time.sleep, rng=None, use_sheet: bool = True,
                 attach: str | None = None, bcc: str = "", lane: tuple[int, int] | None = None, whatsapp: bool = True,
                 tab_suffix: str = "", also_stores: list[str] | tuple = (), test_to: list[str] | tuple = (),
                 mx=None):
        self.cfg, self.store = cfg, store
        self.o = cfg["outreach"]
        # Several Gmail accounts (scripts/local_run.py): each one is a "lane" with its own memory (store) and its own
        # Outreach and Email Preview tabs, and takes only its share of the businesses (lane = (this one, how many)),
        # so no business is e-mailed from two accounts. The WhatsApp queue and the letters are the first lane's job.
        self.lane = lane if lane and lane[1] > 1 else None
        # ... and, on top of the split, each account reads the other accounts' memory before it picks a business:
        # an address, a business or a website domain any of them e-mailed is never e-mailed by another.
        self.also_stores = [p for p in also_stores if p and Path(p).is_file()]
        self.whatsapp = whatsapp
        if tab_suffix:
            tabs = dict(self.o["tabs"])
            for k in ("outreach", "preview", "team"):
                tabs[k] = f"{tabs[k]}{tab_suffix}"
            self.o = {**self.o, "tabs": tabs}
        # The repository is public: the owner's number and alert address can come from GitHub secrets instead.
        env_sender = {k: os.environ.get(v, "").strip() for k, v in (("phone", "OUTREACH_SENDER_PHONE"),
                                                                    ("notify_email", "OUTREACH_NOTIFY_EMAIL"),
                                                                    ("postal_address", "OUTREACH_POSTAL_ADDRESS"))}
        if any(env_sender.values()):
            self.o = {**self.o, "sender": {**self.o["sender"], **{k: v for k, v in env_sender.items() if v}}}
        # SENDING_PLAN=safe in settings.txt (17 Dec 2026): the careful daily limits cold-e-mail tools advise for free
        # Gmail accounts - about 35 a day each (10, 20, 30 a day for a new account), never more than 40 in 24 hours.
        if os.environ.get("SENDING_PLAN", "").strip().lower() == "safe":
            self.o = {**self.o, "email": {**self.o["email"], **SAFE_PLAN}}
        self.rules = country.active().rules
        self.lang = country.active().language
        self.now, self.sleep = now_fn, sleep_fn
        self.rng = rng or random.Random()
        self.max_emails = max_emails
        self.test_to = [a.strip() for a in test_to if a and "@" in a]   # the spam test: only these get it
        self.bcc = bcc                  # a blind copy of each first e-mail (the owner checking what leads receive)
        # The PDFs for the first e-mail (e.g. marketing/pitch.pdf): the --attach option (once or more), else
        # [outreach.email] attachment. The first is named after the brand ("Aurenflow-overview.pdf"), the others keep
        # their own file names ("Aurenflow-customer-growth.pdf").
        paths = attach if attach is not None else str(self.o["email"].get("attachment") or "")
        paths = [p for p in ([paths] if isinstance(paths, str) else list(paths)) if p]
        brand = re.sub(r"[^A-Za-z0-9]+", "-", str(self.o["sender"].get("business") or "")).strip("-")
        self.attachments = [((f"{brand}-overview.pdf" if brand and i == 0 else os.path.basename(p)), Path(p).read_bytes())
                            for i, p in enumerate(paths)]
        self.attachment = self.attachments[0] if self.attachments else None
        if live is None:
            live = self.o["mode"] == "live" or os.environ.get("OUTREACH_LIVE", "").strip().lower() in ("1", "true", "yes")
        self.live = live
        # The chain filter and the agent team (owner, 23 Dec 2026, ported from WorldReach): settings.txt QUALIFIER=yes
        # skips chains, franchises and larger firms by their website before a first e-mail; TEAM=yes lets the team
        # write a checked opening sentence (the checker gates it; anything short of a pass sends the standard e-mail).
        from . import qualify as Q
        from ..team import live as TEAM
        flag = lambda k: os.environ.get(k, "").strip().lower() in ("1", "yes", "true", "on")   # noqa: E731
        self.qualifier = Q.Qualifier(store) if flag("QUALIFIER") else None
        self.team = TEAM.LiveTeam(store, self.o) if self.live and flag("TEAM") else None
        self.qualified_out = 0
        addr = os.environ.get("OUTREACH_GMAIL_ADDRESS", "").strip()
        pw = os.environ.get("OUTREACH_GMAIL_APP_PASSWORD", "").strip()
        self.sender = sender if sender is not None else (GmailSender(addr, pw) if addr and pw else None)
        self.inbox = inbox if inbox is not None else (GmailInbox(addr, pw) if addr and pw else None)
        self.client = client
        self.use_sheet = use_sheet
        self.notes: list[str] = []
        self.code = 0
        self.stats = {"new": 0, "followups": 0, "bounces": 0, "positive": 0, "negative": 0, "other": 0,
                      "wa_queued": 0, "wa_done": 0, "planned": 0, "letters_queued": 0, "not_emailed_by_rule": 0,
                      "not_a_fit": 0, "no_mail_server": 0}
        # Before a first e-mail to an address on the business's own domain: does that domain still take e-mail?
        # (owner, 21 Dec 2026: "drop bad addresses before sending"). A DNS lookup only - no mail server is contacted;
        # a lookup that fails (no internet, DNS trouble) never drops an address. Tests pass mx=None.
        self.mx = mx if mx is not None else MXChecker()
        self.letter_rows: list[list] = []
        self.status_updates: dict[str, str] = {}
        self.new_replies: list[dict] = []
        self.preview: list[list] = []
        self.wa_rows: list[list] = []
        self.sent_log: list[list] = []       # (lead id, business, to, result, subject, body) of this run's e-mails
        self.leads: list[Lead] = []
        self.by_key: dict[str, Lead] = {}

    # ------------------------------------------------------------------ helpers
    def _local(self, ts=None):
        return local_now(self.cfg.tz, self.now() if ts is None else ts)

    def _today(self) -> str:
        return self._local().date().isoformat()

    def _set_status(self, lead: Lead | None, status: str) -> None:
        if lead and lead.system_managed:
            self.status_updates[lead.key] = status
            lead.status = status

    def _suppress_lead(self, lead: Lead | None, reason: str, source: str) -> None:
        if not lead:
            return
        for e in lead.emails + lead.unverified_emails:
            self.store.suppress(e, "email", reason, source)
        for e164, _ in lead.phones:
            self.store.suppress(e164, "phone", reason, source)
        for e164 in lead.whatsapp:
            self.store.suppress(e164, "phone", reason, source)
        self.store.conn.execute("UPDATE threads SET stage='opted_out', next_due=NULL, updated_at=? WHERE lead_key=? AND stage='active'",
                                (self.now(), lead.key))

    def _score(self, lead: Lead) -> tuple:
        boost = set(self.o.get("boost_categories") or [])
        return (PRIORITY_RANK.get(lead.priority.lower(), 3), 0 if lead.category_key in boost else 1,
                0 if lead.signals else 1, 0 if lead.usp else 1, _id_num(lead.lead_id))

    def _sender_problem(self) -> str:
        s = self.o["sender"]
        missing = [k for k in ("name", "business", "phone") if not str(s.get(k, "")).strip()]
        if self.rules.postal_address_required and not str(s.get("postal_address", "")).strip():
            missing.append("postal_address")
        if missing:
            hint = " (the phone can be the OUTREACH_SENDER_PHONE secret)" if "phone" in missing else ""
            if "postal_address" in missing:
                hint += (" (the postal address - required in every e-mail in " + country.active().name +
                         " - can be the OUTREACH_POSTAL_ADDRESS secret)")
            return f"fill in [outreach.sender] {', '.join(missing)} in the config before going live{hint}"
        if self.sender is None:
            return "set the OUTREACH_GMAIL_ADDRESS and OUTREACH_GMAIL_APP_PASSWORD secrets before going live"
        return ""

    # ------------------------------------------------------------------ run
    def run(self) -> tuple[int, dict]:
        if not self.o.get("enabled", True):
            return 0, {"status": "outreach disabled in the config"}
        if self.live:
            problem = self._sender_problem()
            if problem:
                self.notes.append(problem)
                return 1, self._summary("not started")
            self._new_address()
            self._gmail_cap_from_pause()
        sheet = None
        if self.use_sheet:
            if self.client is None:
                if not self.cfg.sheet_id:
                    self.notes.append("no Google Sheet configured (RQ_SHEET_ID)")
                    return 1, self._summary("not started")
                self.client = SheetsClient(self.cfg.sheet_id)
            sheet = OutreachSheet(self.client, self.o["tabs"], self.cfg["sheets"]["leads_tab"])
            try:
                sheet.ensure_tabs()
                self.leads = read_leads(self.client, self.cfg["sheets"]["leads_tab"], self.cfg)
                self.by_key = {lead.key: lead for lead in self.leads}
                self._sync_dnc(sheet)
                if self.whatsapp:
                    self._sync_whatsapp(sheet)
                    self._sync_letters(sheet)
                    if not self.store.get("wa_prices_dropped"):     # once: the messages queued before 15 October
                        n = sheet.drop_old_prices(str(self.o.get("offer") or ""))
                        if n:
                            self.notes.append(f"{n} waiting WhatsApp message(s) now without the old price line")
                        if self.live:
                            self.store.set("wa_prices_dropped", 1)
            except SheetsError as exc:
                self.notes.append(f"Google Sheet error: {exc}")
                return 2, self._summary("sheet error")
        self.by_key = {lead.key: lead for lead in self.leads}
        if self.test_to:
            self._send_test()
            return self.code, self._summary("test")
        self._check_inbox()
        self._mark_no_reply()
        self._send_emails()
        if self.whatsapp:
            self._whatsapp_queue()
            self._letters_queue()
        status = "ok"
        if sheet is not None:
            try:
                self._write_sheet(sheet)
            except SheetsError as exc:
                self.notes.append(f"Google Sheet error while saving results: {exc}")
                self.code = max(self.code, 2)
                status = "sheet error"
        self._notify_owner()
        summary = self._summary(status)
        if sheet is not None and (self._did_something() or self.notes):
            try:
                sheet.append("report", [self._report_row()])
            except SheetsError:
                pass
        return self.code, summary

    def _did_something(self) -> bool:
        s = self.stats
        return any(s[k] for k in ("new", "followups", "bounces", "positive", "negative", "other", "wa_queued", "planned",
                                  "letters_queued"))

    # ------------------------------------------------------------------ owner input from the sheet
    def _sync_dnc(self, sheet: OutreachSheet) -> None:
        for value, reason in sheet.read_dnc():
            v = value.strip()
            if v.startswith("@") and "." in v:
                self.store.suppress(v, "domain", reason or "added by owner", "sheet", in_sheet=True)
            elif "@" in v:
                self.store.suppress(v, "email", reason or "added by owner", "sheet", in_sheet=True)
            else:
                p = parse_phone(v, self.cfg["campaign"].get("country", "IN"))
                if p:
                    self.store.suppress(p[0], "phone", reason or "added by owner", "sheet", in_sheet=True)
            # anything already listed in the tab needs no second row
            self.store.conn.execute("UPDATE suppression SET in_sheet=1 WHERE value=?", (v.lower(),))

    def _sync_whatsapp(self, sheet: OutreachSheet) -> None:
        region = self.cfg["campaign"].get("country", "IN")
        for key, number, cell in sheet.read_whatsapp_results():
            code = result_code(cell)
            p = parse_phone(number, region) if number else None
            if not p:
                continue
            row = self.store.one("SELECT result FROM wa WHERE phone=?", (p[0],))
            if row is None:
                # Listed in the tab but unknown here (memory lost): remember it so it is never queued twice.
                lead = self.by_key.get(key)
                self.store.conn.execute("INSERT OR IGNORE INTO wa(phone,lead_key,lead_id,business,reason,queued_day,result,updated_at) "
                                        "VALUES(?,?,?,?,?,?,?,?)", (p[0], key, lead.lead_id if lead else "", lead.business if lead else "",
                                                                    "listed", "", code, self.now()))
                if code == "not_interested":
                    self.store.suppress(p[0], "phone", "not interested (WhatsApp)", "whatsapp")
                    self._suppress_lead(lead, "not interested (WhatsApp)", "whatsapp")
                continue
            if not code or row["result"] == code:
                continue
            self.store.conn.execute("UPDATE wa SET result=?, updated_at=? WHERE phone=?", (code, self.now(), p[0]))
            if code in WA_SENT:
                self.store.conn.execute("INSERT OR IGNORE INTO wa_sent(phone, day) VALUES(?,?)", (p[0], self._today()))
            self.stats["wa_done"] += 1
            lead = self.by_key.get(key)
            if code == "not_interested":
                self.store.suppress(p[0], "phone", "not interested (WhatsApp)", "whatsapp")
                self._suppress_lead(lead, "not interested (WhatsApp)", "whatsapp")
                self._set_status(lead, STATUS_OPTED_OUT)
            elif code == "interested":
                self._set_status(lead, STATUS_INTERESTED)
            elif code in ("sent", "replied") and lead and lead.status.strip().lower() in ("", "new"):
                self._set_status(lead, STATUS_WHATSAPP)          # one channel at a time: no e-mail on top

    # ------------------------------------------------------------------ inbox
    def _check_inbox(self) -> None:
        if not self.o["email"]["enabled"] and self.max_emails is None and \
                not self.store.scalar("SELECT COUNT(*) FROM threads", (), 0):
            return              # e-mail paused and nothing ever sent: no replies to read (and no hourly login errors)
        if self.inbox is None:
            if self.live:
                self.notes.append("inbox not checked: Gmail secrets missing")
            return
        threads = self.store.q("SELECT email, msgids FROM threads")
        known = {t["email"] for t in threads}
        msgids = {}
        for t in threads:
            for m in self.store.msgids(t):
                msgids[m] = t["email"]
        try:
            events, last_uid, validity = self.inbox.scan(known_emails=known, known_msgids=msgids,
                                                         last_uid=self.store.get("imap_last_uid"),
                                                         uidvalidity=self.store.get("imap_uidvalidity"))
        except Exception as exc:  # noqa: BLE001 - an inbox problem must not stop sending or the sheet update
            msg = f"could not read the Gmail inbox: {type(exc).__name__}: {exc}"
            if "application-specific password" in msg.lower():
                msg = ("Gmail refused the login: OUTREACH_GMAIL_APP_PASSWORD must be a Gmail App Password "
                       "(myaccount.google.com/apppasswords, 2-Step Verification on), not the account's normal password")
            self.notes.append(msg[:300])
            if self.live:
                self.code = max(self.code, 2)
            return
        now, today = self.now(), self._today()
        yes_pdf: list = []                  # they said yes: the 2-page overview goes to them (after the records)
        with self.store.tx():
            for ev in events:
                t = self.store.thread(ev.email)
                lead = self.by_key.get(t["lead_key"]) if t else None
                if ev.kind == "bounce":
                    if t and t["stage"] != "bounced":
                        self.store.conn.execute("UPDATE threads SET stage='bounced', next_due=NULL, updated_at=? WHERE email=?",
                                                (now, ev.email))
                        why = {"blocked": "bounce: blocked as spam/policy (5.7.x)", "not_found": "bounce: address not found"}
                        self.store.conn.execute("INSERT INTO sends(email,lead_key,step,sent_at,day,status,error) VALUES(?,?,?,?,?,?,?)",
                                                (ev.email, t["lead_key"], t["step"], now, today, "bounced",
                                                 why.get(bounce_reason(ev.text), "bounce message")))
                        self.store.suppress(ev.email, "email", "bounced (" + why.get(bounce_reason(ev.text), "bounce message")
                                            .removeprefix("bounce: ") + ")", "bounce")
                        self.stats["bounces"] += 1
                        self._set_status(lead, STATUS_BOUNCED)
                    continue
                if ev.reply_kind == "auto" or t is None:
                    continue
                # Within 2 minutes of our e-mail no person has read and answered it (the relaunch, 11 December 2026).
                if ev.at and t["last_sent"] and 0 <= ev.at - float(t["last_sent"]) < AUTO_REPLY_SECONDS:
                    continue
                stage = "opted_out" if ev.reply_kind == "negative" else "replied"
                self.store.conn.execute("UPDATE threads SET stage=?, next_due=NULL, reply_kind=?, reply_at=?, reply_snippet=?, updated_at=? "
                                        "WHERE email=?", (stage, ev.reply_kind, now, snippet(ev.text), now, ev.email))
                self.store.conn.execute("INSERT INTO replies(email,lead_key,kind,received_at,snippet,imap_uid) VALUES(?,?,?,?,?,?)",
                                        (ev.email, t["lead_key"], ev.reply_kind, now, snippet(ev.text, 1000), ev.uid))
                self.stats[ev.reply_kind] += 1
                if ev.reply_kind == "negative":
                    self.store.suppress(ev.email, "email", "asked not to be contacted", "reply")
                    self._suppress_lead(lead, "asked not to be contacted", "reply")
                    self._set_status(lead, STATUS_OPTED_OUT)
                elif ev.reply_kind == "positive":
                    self._set_status(lead, STATUS_INTERESTED)
                    self._queue_opted_in(lead, t)
                    yes_pdf.append((t, lead))
                else:
                    self._set_status(lead, STATUS_REPLIED)
                self.new_replies.append({"email": ev.email, "kind": ev.reply_kind, "text": ev.text, "lead": lead,
                                         "lead_key": t["lead_key"], "lead_id": t["lead_id"], "business": t["business"]})
            self.store.set("imap_last_uid", last_uid)
            self.store.set("imap_uidvalidity", validity)
        for t, lead in yes_pdf:
            self._send_overview(t, lead)

    def _send_overview(self, t, lead: Lead | None) -> None:
        """A yes to "Shall I send the 2-page overview?": the PDF goes to them, once, in the same conversation (the
        relaunch, 11 December 2026: the PDF only to people who say yes)."""
        e = self.o["email"]
        if not (self.live and self.sender and self.attachments and e.get("pdf_on_yes", True)):
            return
        key = f"overview_sent:{t['email']}"
        if self.store.get(key):
            return
        s = self.o["sender"]
        ctx = T.context(lead or self._stub(t), self.o, self.lang)
        body = T.render(e.get("pdf_reply") or PDF_REPLY, ctx)
        subject = t["subject"] if (t["subject"] or "").lower().startswith("re:") else f"Re: {t['subject']}"
        ids = self.store.msgids(t)
        msg = build_message(sender_name=s.get("name", ""), sender_addr=self.sender.address, to=t["email"],
                            subject=subject, body=body, in_reply_to=ids[-1] if ids else "", references=ids,
                            attachments=self.attachments)
        try:
            res = self.sender.send(msg)
            self.sender.close()
        except Exception as exc:  # noqa: BLE001 - a failed PDF must never stop the run; tried again next run
            self.notes.append(f"could not send the overview to {t['email']}: {type(exc).__name__}: {exc}"[:200])
            return
        if res.maybe_sent:              # "unknown" too: it may have gone, so it is not sent a second time
            self.store.set(key, self.now())
            with self.store.tx():
                self.store.conn.execute("INSERT INTO sends(email,lead_key,step,msgid,sent_at,day,status) VALUES(?,?,?,?,?,?,?)",
                                        (t["email"], t["lead_key"], t["step"], msg["Message-ID"], self.now(),
                                         self._today(), "sent"))
            self.notes.append(f"2-page overview sent to {t['email']} (they said yes)")
        else:
            self.notes.append(f"the overview to {t['email']} was not sent ({res.status}) - tried again next run")

    def _queue_opted_in(self, lead: Lead | None, t) -> None:
        """They said yes by e-mail: put their mobile at the top of today's WhatsApp queue."""
        if not lead or not self.o["whatsapp"]["enabled"]:
            return
        numbers = lead.whatsapp + [m for m in lead.mobiles() if m not in lead.whatsapp]
        if not numbers:
            return
        phone = numbers[0]
        row = self.store.one("SELECT result, reason FROM wa WHERE phone=?", (phone,))
        if row is not None and (row["reason"] == "opted_in" or row["result"] == "not_interested"):
            return
        self.store.conn.execute("INSERT INTO wa(phone,lead_key,lead_id,business,reason,queued_day,result,updated_at) VALUES(?,?,?,?,?,?,?,?) "
                                "ON CONFLICT(phone) DO UPDATE SET reason='opted_in', queued_day=excluded.queued_day, result='', "
                                "updated_at=excluded.updated_at",
                                (phone, lead.key, lead.lead_id, lead.business, "opted_in", self._today(), "", self.now()))
        self.wa_rows.append(self._wa_row(lead, phone, "opted_in"))
        self.stats["wa_queued"] += 1

    def _mark_no_reply(self) -> None:
        """Conversations that finished all follow-ups without a reply: tell the owner (a call may still work)."""
        cutoff = self.now() - NO_REPLY_AFTER_DAYS * 86400
        for t in self.store.q("SELECT email, lead_key FROM threads WHERE stage='completed' AND last_sent < ?", (cutoff,)):
            self.store.conn.execute("UPDATE threads SET stage='no_reply', updated_at=? WHERE email=?", (self.now(), t["email"]))
            self._set_status(self.by_key.get(t["lead_key"]), STATUS_DONE)

    # ------------------------------------------------------------------ e-mail
    def _daily_cap(self, today: str) -> int:
        e = self.o["email"]
        days = self.store.scalar("SELECT COUNT(DISTINCT day) FROM sends WHERE status='sent' AND day < ?", (today,), 0)
        return min(e["max_per_day"], e["start_per_day"] + e["step"] * (days // e["step_every_days"]))

    def _new_address(self) -> None:
        """A new Gmail address in this account's place (29 November 2026: Google locked das.ravik003 and the owner
        made a new account, das.ravik008) is a new sender to Gmail: it starts again with the slower plan for new
        accounts ([outreach.email] new_account_plan) instead of carrying on at the old address's full speed, reads
        its own inbox from the start, and is not held by a pause of the old address. What the old address did (who
        got which e-mail, the Do Not Contact list) stays. A Gmail account the robot has no memory for is new too."""
        addr = str(getattr(self.sender, "address", "") or "").strip().lower()
        if not addr:
            return
        before, slow = self.store.get("sender_address"), self.store.get("slow_start")
        was = ""
        if before and before != addr:
            was = before
        elif slow is None and not self.store.get("plan_started"):
            was = "-"                                  # no memory: a new account, nothing to say
        elif slow is None:
            # The first run of this version (29 November 2026), which knows no earlier address. An account that sent
            # fewer than 10 e-mails between 36 and 12 hours ago had stopped (das.ravik003, locked): what it sends
            # from now is a new address, even one that already sent a first batch at full speed in the last 12
            # hours. One that kept sending (das.ravik002: hundreds a day) carries on.
            now = self.now()
            if self.store.scalar("SELECT COUNT(*) FROM sends WHERE status='sent' AND sent_at>=? AND sent_at<?",
                                 (now - 36 * 3600, now - 12 * 3600), 0) < 10:
                was = "its earlier address"
        if was:
            self.store.set("slow_start", True)
        if was and was != "-":
            for key in ("plan_started", "plan_sig", "imap_last_uid", "imap_uidvalidity", "gmail_cap", "gmail_cap_at"):
                self.store.set(key, None)
            self.store.set("paused_until", 0)
            self.notes.append(f"new Gmail address {addr} (was {was}): it starts slowly again (the plan for new "
                              "accounts)")
        elif slow is None:
            self.store.set("slow_start", False)
        self.store.set("sender_address", addr)

    def _gmail_cap_from_pause(self) -> None:
        """An account paused for Gmail's daily limit before AR kept such limits (5 December 2026: das.ravik008, 24 a
        day) learns its share from that pause now, instead of hitting the limit once more."""
        if self.store.get("gmail_cap") or "daily user sending limit" not in str(self.store.get("pause_reason") or "").lower():
            return
        n = self.store.scalar("SELECT COUNT(*) FROM sends WHERE sent_at>=? AND status IN ('sent','invalid')",
                              (self.now() - 86400,), 0)
        if n:
            self.store.set("gmail_cap", max(5, int(n * 0.8)))
            self.store.set("gmail_cap_at", self.now())

    def _plan(self) -> list:
        """The sending plan of this account: the slower one while it is a new account, else [outreach.email] plan."""
        e = self.o["email"]
        return (e.get("new_account_plan") or e["plan"]) if self.store.get("slow_start") else e["plan"]

    def _plan_left(self) -> tuple[int, int] | None:
        """[outreach.email] plan: (e-mails this account may send now, the plan's e-mails in the next 24 hours); None
        without a plan. The plan starts with the first run that sees it (a changed plan starts again). Each run may
        send up to the end of the coming hour; what a missed run did not send is sent by the next ones."""
        e = self.o["email"]
        if not e.get("plan"):
            return None
        plan = self._plan()
        sig = jdump([plan, e.get("plan_then") or []])
        start = float(self.store.get("plan_started", 0) or 0)
        if not start or self.store.get("plan_sig") != sig:
            start = self.now()
            if self.live:              # a dry run (the login test of  check ) does not start the plan's clock
                self.store.set("plan_started", start)
                self.store.set("plan_sig", sig)
        hours = (self.now() - start) / 3600
        then = e.get("plan_then") or None
        sent = self.store.scalar("SELECT COUNT(*) FROM sends WHERE sent_at>=? AND status IN ('sent','invalid')", (start,), 0)
        left = max(0, math.floor(sending_plan.allowed(plan, then, hours + 1) + 1e-9) - sent)
        return left, round(sending_plan.allowed(plan, then, hours + 24) - sending_plan.allowed(plan, then, hours))

    def _left_in_24h(self) -> int:
        """Gmail stops an account for a day at about 500 e-mails in 24 hours (follow-ups count): never near that."""
        cap = sending_plan.own_cap(int(self.o["email"].get("max_per_24h") or 0), self.store.get("gmail_cap"),
                                   self.store.get("gmail_cap_at"), self.now())
        if (h := self._health_cap()) is not None:
            cap = min(cap, h) if cap > 0 else h
        if cap <= 0:
            return 10**9
        sent = self.store.scalar("SELECT COUNT(*) FROM sends WHERE sent_at>=? AND status IN ('sent','invalid')",
                                 (self.now() - 86400,), 0)
        return max(0, cap - sent)

    def _health_cap(self) -> int | None:
        """The account's health (owner, 22-23 Dec 2026: "reach 100 a day without getting banned"): with bounces close to
        the bounce brake (80% of its rate: 9.6% in India, of at least pause_min_sends e-mails since the last pause), the plan
        may not take the account above its best day of the last week; None when it is healthy and the plan decides."""
        e = self.o["email"]
        now = self.now()
        sent, bounced = self._bounce_window()            # as the bounce brake counts them ('invalid' = bounced)
        hold = 0.8 * float(e.get("pause_bounce_rate") or 0.05)    # close to the brake: growth stops
        if not (sent >= int(e.get("pause_min_sends") or 20) and bounced / sent >= hold):
            return None
        today = self._local(now).date().isoformat()
        best = self.store.scalar("SELECT MAX(n) FROM (SELECT COUNT(*) AS n FROM sends WHERE sent_at>=? AND day<? AND "
                                 "status IN ('sent','invalid') GROUP BY day)", (now - 7 * 86400, today), 0)
        return max(5, int(best)) if best else None

    def _window(self, local: datetime) -> tuple[bool, str, datetime]:
        """(may e-mails go out now, why not, when today's sending ends). Sending hours are window_start..window_end and,
        for follow-ups and what is left over, edge_start..edge_end around them (owner, 19 Dec 2026)."""
        e = self.o["email"]
        first, last = _edges(e)
        end = local.replace(hour=_minutes(last) // 60, minute=_minutes(last) % 60, second=0, microsecond=0)
        if DAY_NAMES[local.weekday()] not in e["days"]:
            return False, "not a sending day", end
        if local.date().isoformat() in [str(d) for d in e.get("skip_dates") or []]:
            return False, "date listed in skip_dates", end
        if not self._phase(local):
            return False, f"outside sending hours ({first}-{last})", end
        return True, "", end

    def _phase(self, local: datetime) -> str:
        """"core" in window_start..window_end, "edge" in the hours around it (edge_start, edge_end), "" otherwise."""
        e = self.o["email"]
        first, last = _edges(e)
        now_m = local.hour * 60 + local.minute
        if _minutes(e["window_start"]) <= now_m < _minutes(e["window_end"]):
            return "core"
        return "edge" if _minutes(first) <= now_m < _minutes(last) else ""

    def _run_share(self, local: datetime, end: datetime) -> float:
        """This hourly run's part of what is left of today: an hour in the window counts 1, one around it less
        (edge_weight), so that a whole day sends about core_share of its e-mails in the window."""
        w_edge = edge_weight(self.o["email"])
        weights, t = [], local
        while t < end:
            p = self._phase(t)
            weights.append(1.0 if p == "core" else w_edge if p == "edge" else 0.0)
            t += timedelta(hours=1)
        total = sum(weights)
        return weights[0] / total if weights and total > 0 else 1.0

    def _phase_quota(self, per_day: int, local: datetime) -> int:
        """What this run may send so that the day's e-mails split about core_share in the window and the rest around
        it: what is left of the day's e-mails times this run's part of the runs still to come today (_run_share; an
        hour in the window counts more). A run missed earlier today is made up by the later ones."""
        midnight = local.replace(hour=0, minute=0, second=0, microsecond=0)
        sent = self.store.scalar("SELECT COUNT(*) FROM sends WHERE sent_at>=? AND status IN ('sent','invalid')",
                                 (midnight.timestamp(),), 0)
        _ok, _why, end = self._window(local)
        return max(0, math.ceil((per_day - sent) * self._run_share(local, end)))

    def _send_emails(self) -> None:
        e = self.o["email"]
        if not e["enabled"] and self.max_emails is None:
            # Paused by the owner; a manual run with "max_emails" still sends that many (test e-mails).
            self.notes.append("e-mail sending paused in the config ([outreach.email] enabled = false)")
            return
        if self.max_emails == 0:
            self.notes.append("check only: replies and bounces read, no e-mail sent")
            return
        local = self._local()
        today = local.date().isoformat()
        used = self.store.scalar("SELECT COUNT(*) FROM sends WHERE day=? AND status IN ('sent','invalid')", (today,), 0)
        planned = self._plan_left()
        if planned is None:
            cap = self._daily_cap(today)
            remaining = max(0, cap - used)
        else:
            remaining, cap = planned          # the plan: what is due now; "daily limit" = its next 24 hours
        remaining = min(remaining, self._left_in_24h())
        self.cap, self.used_today = cap, used
        if not self.live:
            n = remaining if self.max_emails is None else min(self.max_emails, remaining)
            for item in self._pick(n):
                msg = self._compose(item)
                self.preview.append([today, item["lead"].lead_id, item["lead"].business, item["email"],
                                     msg["Subject"], body_text(msg), item["lead"].key])
            self.stats["planned"] = len(self.preview)
            self._dry_run_login_check()
            return
        paused = float(self.store.get("paused_until", 0) or 0)
        if paused > self.now() and self._outdated_bounce_pause(str(self.store.get("pause_reason", ""))):
            # A bounce pause the brake as set now would not have made (an earlier version paused two days, or at 5%):
            # ended now, and sending starts afresh, judged on the new e-mails only.
            self.store.set("paused_until", 0)
            self.store.set("bounce_window_from", self.now())
            self.notes.append("the earlier bounce pause was lifted: sending starts afresh (judged on new e-mails)")
            paused = 0
        if paused > self.now():
            self.notes.append(f"sending paused until {fmt_local(self.cfg.tz, paused)} ({self.store.get('pause_reason', '')})")
            return
        ok, why, end = self._window(local)
        if not ok and self.max_emails is None:
            self.notes.append(f"no e-mails this run: {why}")
            return
        if not ok:
            # A manual test run ("max_emails") goes out now, whatever the time.
            self.notes.append(f"manual test run: sending now although it is {why}")
            end = local + timedelta(hours=1)
        if remaining <= 0:
            return
        problem = self.sender.check()
        if problem:
            # Nothing is attempted (no lead is touched) until Gmail accepts the login.
            self.notes.append(f"no e-mails sent: {problem}")
            self.code = max(self.code, 2)
            return
        n = min(e["max_per_run"], remaining if planned is not None else math.ceil(remaining * self._run_share(local, end)))
        if planned is not None and edge_weight(e) > 0 and self.max_emails is None:
            n = min(n, self._phase_quota(cap, local))   # about core_share in the window (owner, 19 Dec 2026)
        if self.max_emails is not None:
            n = min(self.max_emails, remaining)
        batch = self._pick(n)
        self._send_batch(batch)

    def _send_test(self) -> None:
        """The spam test: the first e-mail the next business would get (same subject, words and PDF), sent only to
        the owner's test addresses. No business is e-mailed and nothing is recorded."""
        if not self.live or self.sender is None:
            self.notes.append("test: needs the live mode and the Gmail login")
            self.code = max(self.code, 2)
            return
        # The due follow-ups come first in _pick: look past all of them for the first new business (20 Dec 2026:
        # with 87 follow-ups waiting over a weekend, the first five held no new business and no test went out).
        due = self.store.scalar("SELECT COUNT(*) FROM threads WHERE stage='active' AND next_due IS NOT NULL "
                                "AND next_due <= ?", (self.now(),), 0)
        item = next((x for x in self._pick(due + 5) if x["kind"] == "new"), None)
        if item is None:
            self.notes.append("test: no business left to take the e-mail's words from")
            self.code = max(self.code, 2)
            return
        msg = self._compose(item)
        if "Bcc" in msg:
            del msg["Bcc"]
        try:
            for addr in self.test_to:
                one = copy.deepcopy(msg)
                del one["To"]
                one["To"] = addr
                res = self.sender.send(one)
                self.notes.append(f"test e-mail to {addr}: {res.status}" + (f" ({res.detail[:120]})" if not res.ok else "")
                                  + f" - subject \"{msg['Subject']}\", written for {item['lead'].business}")
                if not res.ok:
                    self.code = max(self.code, 2)
        finally:
            self.sender.close()

    def _dry_run_login_check(self) -> None:
        if self.sender is None:
            self.notes.append("dry-run: nothing sent (Gmail secrets not set yet)")
            return
        problem = self.sender.check()
        self.notes.append("dry-run: nothing sent; " + (f"Gmail login FAILED - {problem}" if problem else "Gmail login OK"))
        if problem:
            self.code = max(self.code, 2)

    def _others(self, sql: str) -> set:
        """One column from the other Gmail accounts' memory (read only)."""
        out: set = set()
        for path in self.also_stores:
            try:
                con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=30)
                try:
                    out |= {r[0] for r in con.execute(sql).fetchall() if r[0]}
                finally:
                    con.close()
            except sqlite3.Error as exc:
                # Without it the split by domain still keeps the accounts apart; say so, and send nothing new.
                self.notes.append(f"could not read the other account's memory ({exc}) - no new e-mails this run")
                raise
        return out

    def _pick(self, n: int) -> list[dict]:
        if n <= 0:
            return []
        e = self.o["email"]
        now = self.now()
        out: list[dict] = []
        sup = {r["value"] for r in self.store.q("SELECT value FROM suppression")}
        blocked = lambda *vals: any(v and v.lower() in sup for v in vals)  # noqa: E731
        # 1. follow-ups that are due
        # (owner, 21 Dec 2026: every business gets a follow-up 3 to 5 days after the first e-mail) first follow-ups
        # still inside their 5-day window go first (closing soonest first), then late ones, then the later follow-ups
        due = self.store.q("SELECT * FROM threads WHERE stage='active' AND next_due IS NOT NULL AND next_due <= ? "
                           "ORDER BY next_due", (now,))
        for t in sorted(due, key=lambda t: _follow_up_rank(t, now)):
            if len(out) >= n:
                break
            lead = self.by_key.get(t["lead_key"])
            dom = email_domain(t["email"])
            if (self.use_sheet and lead is None) or (lead and not lead.system_managed) or blocked(t["email"], "@" + dom):
                self.store.conn.execute("UPDATE threads SET stage='stopped', next_due=NULL, updated_at=? WHERE email=?", (now, t["email"]))
                continue
            if lead and blocked(*[p for p, _ in lead.phones], *lead.whatsapp):
                self.store.conn.execute("UPDATE threads SET stage='opted_out', next_due=NULL, updated_at=? WHERE email=?", (now, t["email"]))
                continue
            out.append({"kind": "followup", "step": t["step"] + 1, "email": t["email"], "lead": lead or self._stub(t), "thread": t})
        # 2. new conversations, best leads first - only as many as leave room for the follow-ups owed (21 Dec 2026)
        if self.max_emails is None:
            n = min(n, len(out) + self._room_for_new(now))
        if len(out) >= n:
            return out
        used_emails = {r["email"] for r in self.store.q("SELECT email FROM threads")}
        used_leads = {r["lead_key"] for r in self.store.q("SELECT DISTINCT lead_key FROM threads")}
        # One channel at a time: a business waiting in the WhatsApp Queue (it had no e-mail address when it was
        # queued; the e-mail hunt may have found one since) gets no e-mail on top, whichever account's queue it is in.
        # (After WA_STALE_DAYS without a result - a row deleted from the tab, or one that never reached it - no longer.)
        # A business messaged on WhatsApp gets no cold e-mail either (by any account, also before the Leads tab says
        # "WhatsApp sent", which the account that queued it writes at the end of its run).
        sent = ",".join(f"'{r}'" for r in WA_SENT)
        wa_waiting = (f"SELECT DISTINCT lead_key FROM wa WHERE (result='' AND queued_day>='{self._wa_recent()}') "
                      f"OR result IN ({sent})")
        used_leads |= {r["lead_key"] for r in self.store.q(wa_waiting)}
        used_domains = {r["domain"] for r in self.store.q("SELECT DISTINCT domain FROM threads WHERE domain IS NOT NULL")}
        try:
            used_emails |= self._others("SELECT email FROM threads")
            used_leads |= self._others("SELECT DISTINCT lead_key FROM threads")
            used_leads |= self._others(wa_waiting)
            used_domains |= self._others("SELECT DISTINCT domain FROM threads WHERE domain IS NOT NULL")
        except sqlite3.Error:
            return out              # the follow-ups only
        used_business: set[str] = set()
        for k in used_leads:
            if k in self.by_key:
                used_business |= self._business_keys(self.by_key[k])
        rule = self.rules.cold_email
        # Addresses on the business's own website now first (they bounce least), then open data, web search, and
        # last those only an old copy of the website showed (the most likely to be gone).
        # The relaunch (11 December 2026): Kolkata (and the cities near it) first, then a named owner or manager.
        first = [str(c).strip().lower() for c in e.get("first_cities") or [] if str(c).strip()]
        chains = list(self.cfg["filters"].get("exclude_chains") or []) + list(e.get("skip_names") or [])

        def city_rank(ld: Lead) -> int:
            where = f"{ld.lead_id} {ld.area} {getattr(ld, 'address', '')}".lower()
            return 0 if any(where.startswith(c) or c in where for c in first) else 1
        for lead in sorted(self.leads, key=lambda ld: (0 if ld.opted_in else 1, city_rank(ld), 0 if ld.person else 1,
                                                       ld.email_rank, self._score(ld))):
            if len(out) >= n:
                break
            if self.lane and lead_lane(lead, self.lane[1]) != self.lane[0]:
                continue            # another Gmail account's share
            if self._business_keys(lead) & used_business:
                continue            # the same business listed twice: one conversation only
            # Only leads never contacted: the sheet's Status is the durable record, so even if the outreach
            # memory were lost, nobody gets the first e-mail twice.
            if lead.status.strip().lower() not in ("", "new", STATUS_OPTED_IN.lower()) or lead.key in used_leads:
                continue
            if lead.objects_to_advertising and not lead.opted_in:
                continue            # its website says it does not want advertising
            # Chains, big brands, franchises and suppliers: their head office or nobody decides (the relaunch).
            if not lead.opted_in and (is_chain(lead.business, chains) or _not_a_fit(lead.business, e.get("skip_name_words"))):
                self.stats["not_a_fit"] += 1
                continue
            # The country's rules for e-mailing a business that has not asked to hear from us (docs/COMPLIANCE.md).
            if not lead.opted_in and (rule == "consent_only" or (rule == "companies_only" and not lead.is_company)):
                self.stats["not_emailed_by_rule"] += 1
                continue
            if blocked(*[p for p, _ in lead.phones], *lead.whatsapp):
                continue
            if self.qualifier is not None and not lead.opted_in and lead.website:
                verdict = self.qualifier.judge(lead) if self.live else self.qualifier.cached(lead)
                if self.live and verdict is None:
                    continue        # this run's reading time is spent: judged on the next run, not sent unjudged
                if verdict is not None and not verdict[0]:
                    self.stats["not_a_fit"] += 1
                    self.qualified_out += 1
                    continue
            # Guessed addresses are never used where consent may only be inferred from a published address (AU).
            guessed_ok = e["include_unverified"] and rule != "published_role"
            pool = lead.emails + (lead.unverified_emails if guessed_ok else [])
            # Helpdesk inboxes nobody who decides reads are skipped; a person's own address before info@ / contact@.
            pool = [a for a in pool if lead.opted_in or not _skip_inbox(a.split("@")[0], e.get("skip_inboxes"))]
            pool.sort(key=lambda a: 1 if a.split("@")[0].lower() in ROLE_LOCALS else 0)
            for addr in pool:
                dom = email_domain(addr)
                if addr in used_emails or blocked(addr, "@" + dom):
                    continue
                if e["one_per_domain"] and dom not in FREE_MAIL and dom in used_domains:
                    continue
                if dom not in FREE_MAIL and self.mx.has_mx(dom) is False:
                    # the domain has no mail server any more (expired, or e-mail hosting stopped): it would bounce
                    self.stats["no_mail_server"] += 1
                    self.store.suppress(addr, "email", "its domain takes no e-mail (checked before sending)", "check")
                    continue
                out.append({"kind": "new", "step": 1, "email": addr, "lead": lead, "thread": None})
                used_emails.add(addr)
                used_leads.add(lead.key)
                used_business |= self._business_keys(lead)
                if dom not in FREE_MAIL:
                    used_domains.add(dom)
                break
        return out

    @staticmethod
    def _business_keys(lead: Lead) -> set[str]:
        """What identifies the business behind a lead: its website's domain and its name without place words -
        two listings of one hotel ("Mayur Residency" / "Mayur Residency Kolkata") must not get two e-mails."""
        from ..enrich.emails import platform_of, site_label
        from ..enrich.extract import host_of, registrable
        from ..quality import core_name, tokens

        keys = set()
        host = host_of(lead.website) if lead.website and "://" in lead.website else host_of("http://" + lead.website) if lead.website else ""
        if host:
            keys.add("site:" + (host if platform_of(host) else registrable(host)))
        from .. import country

        place_words = {"branch", "outlet", "filiale"} | set(country.active().region_words) | {
            w for w in country.active().generic_words if w in ("india", "kolkata", "calcutta", "howrah", "deutschland")}
        name = "".join(t for t in tokens(core_name(lead.business)) if t not in place_words)
        if len(name) >= 5:
            keys.add("name:" + name)
        return keys

    def _room_for_new(self, now: float) -> int:
        """How many first e-mails this account may start now so that every follow-up stays inside its daily limit
        (owner, 21 Dec 2026: a follow-up 3 to 5 days later for every business). Over the next first-follow-up days
        plus one, the account has (its daily limit x sending days); the follow-ups already owed in that time come
        first, and each new first e-mail needs two places: itself and its own follow-up."""
        e = self.o["email"]
        fu = e.get("follow_up_days") or []
        if not fu:
            return 10**6
        cap = int(e.get("max_per_24h") or 0) or 10**6
        if getattr(self, "cap", 0):
            cap = min(cap, int(self.cap))
        horizon = int(fu[0]) + 1
        start = self._local()
        skip = {str(d) for d in e.get("skip_dates") or []}
        days = sum(1 for i in range(horizon) if DAY_NAMES[(start + timedelta(days=i)).weekday()] in e["days"]
                   and (start + timedelta(days=i)).date().isoformat() not in skip)
        owed = self.store.scalar("SELECT COUNT(*) FROM threads WHERE stage='active' AND next_due IS NOT NULL "
                                 "AND next_due <= ?", (now + horizon * 86400,), 0)
        sent = self.store.scalar("SELECT COUNT(*) FROM sends WHERE day=? AND status IN ('sent','invalid')",
                                 (start.date().isoformat(),), 0)
        room = max(0, (cap * max(1, days) - sent - owed) // 2)
        # Today's places no follow-up can use are not left empty (owner, 23 Dec 2026: "minimum 100 per day"; yes to
        # "once today's due follow-ups are out, each mailbox fills its spare places with new businesses"): the
        # follow-ups due by the end of today keep theirs; later ones may go a day or two after their window.
        day_end = (start.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)).timestamp()
        due_today = self.store.scalar("SELECT COUNT(*) FROM threads WHERE stage='active' AND next_due IS NOT NULL "
                                      "AND next_due < ?", (day_end,), 0)
        spare = max(0, cap - sent - due_today)
        if spare > room:
            return spare
        if room == 0 and owed:
            self.notes.append(f"no new first e-mails for now: {owed} follow-up(s) owed in the next {horizon} days "
                              "take the daily limit first")
        return room

    def _stub(self, t) -> Lead:
        return Lead(key=t["lead_key"], lead_id=t["lead_id"] or "", business=t["business"] or "")

    def _compose(self, item: dict):
        e, s = self.o["email"], self.o["sender"]
        lead = item["lead"]
        ctx = T.context(lead, self.o, self.lang)
        tx = T.texts(self.lang)
        addr = self.sender.address if self.sender else "you@example.com"
        if item["kind"] == "new":
            # pdf_on_first = false (the relaunch, 11 December 2026): first e-mails without the PDF; it goes to those
            # who say yes (_send_overview).
            atts = self.attachments if e.get("pdf_on_first", True) else []
            if atts:
                ctx["attachment_note"] = tx.get("attachment_note_two" if len(atts) > 1 else "attachment_note", "")
            subject = self.rules.subject_prefix + T.render(T.pick(e.get("subjects") or tx["subjects"], lead.key), ctx)
            # The short words (first_text_only, 11 Dec 2026): without the PDF, and since 20 Dec 2026 with it too
            # (they end on the attached overview then; the owner kept the wording); "first" when there are none.
            first = e.get("first_text_only") or None
            ctx["overview_line"] = T.OVERVIEW_ATTACHED if atts else T.OVERVIEW_ASK
            body = T.render(first or e.get("first") or tx["first"], ctx)
            if self.team is not None:
                body = self.team.first_body(lead, ctx, subject, body)
            msg = build_message(sender_name=s.get("name", ""), sender_addr=addr, to=item["email"], subject=subject, body=body,
                                attachments=atts or None)
            if self.bcc:
                msg["Bcc"] = self.bcc   # smtplib sends it to this address too and removes the header
            return msg
        t = item["thread"]
        follow_ups = e.get("follow_ups") or tx["follow_ups"]
        subject = t["subject"] if (t["subject"] or "").lower().startswith("re:") else f"Re: {t['subject']}"
        ids = self.store.msgids(t)
        # The same PDF on the follow-ups (owner, 20 Dec 2026: every outreach e-mail carries it).
        # 21 Dec 2026: also when the first e-mail went without it (the owner: the PDF on the follow-ups instead).
        atts = self.attachments if e.get("pdf_on_follow_ups") else []
        ctx["overview_line"] = T.OVERVIEW_ATTACHED if atts else T.OVERVIEW_ASK
        body = T.render(follow_ups[min(item["step"] - 2, len(follow_ups) - 1)], ctx)
        return build_message(sender_name=s.get("name", ""), sender_addr=addr, to=item["email"], subject=subject, body=body,
                             in_reply_to=ids[-1] if ids else "", references=ids, attachments=atts or None)

    def _send_batch(self, batch: list[dict]) -> None:
        e = self.o["email"]
        started = self.now()
        budget = float(e["run_budget_minutes"]) * 60
        temp_failures = 0
        bounces_today = self.store.scalar("SELECT COUNT(*) FROM sends WHERE day=? AND status IN ('invalid','bounced')",
                                          (self._today(),), 0)
        # spread_minutes: the run's e-mails spread evenly over that many minutes (an hour's 17 e-mails about 2.5
        # minutes apart), never closer than min_gap_seconds nor further than max_gap_seconds; a little random.
        spread = float(e.get("spread_minutes") or 0) * 60
        even = min(float(e["max_gap_seconds"]), max(float(e["min_gap_seconds"]), spread / max(1, len(batch))))
        try:
            for i, item in enumerate(batch):
                if i:
                    gap = (max(float(e["min_gap_seconds"]), even * self.rng.uniform(0.8, 1.2)) if spread else
                           self.rng.uniform(float(e["min_gap_seconds"]), float(e["max_gap_seconds"])))
                    if self.now() - started + gap > budget:
                        self.notes.append("run time budget reached - the rest goes out in the next run")
                        break
                    self.sleep(gap)
                    if self.max_emails is None and not self._window(self._local())[0]:
                        break
                try:
                    msg = self._compose(item)
                    res = self.sender.send(msg)
                    # The internet dropped for a moment: wait a minute and send the same e-mail again (5 times at
                    # most, within the run's time) before leaving the rest to the next run.
                    tries = 0
                    while res.status == "network" and tries < NETWORK_RETRIES and \
                            self.now() - started + NETWORK_RETRY_S <= budget:
                        tries += 1
                        self.sleep(NETWORK_RETRY_S)
                        res = self.sender.send(msg)
                except Exception as exc:  # noqa: BLE001 - one odd lead must never stop the run
                    self.notes.append(f"skipped {item['email']}: {type(exc).__name__}: {exc}"[:200])
                    continue
                self._record(item, msg, res)
                self.sent_log.append([item["lead"].lead_id, item["lead"].business, item["email"], res.status,
                                      msg["Subject"], body_text(msg)])
                if res.ok:
                    temp_failures = 0
                    continue
                if res.status == "unknown":     # recorded as sent (_record): never sent twice
                    self.notes.append(f"{item['email']}: {res.detail[:160]}")
                    continue
                if res.status == "invalid":
                    bounces_today += 1
                    if bounces_today >= e["max_bounces_per_day"]:
                        self._pause(1, f"{bounces_today} addresses bounced today")
                        break
                elif res.status in ("limit", "blocked"):
                    if res.status == "limit":       # Gmail's own limit for this account: stay a fifth below it
                        n = self.store.scalar("SELECT COUNT(*) FROM sends WHERE sent_at>=? AND status IN ('sent','invalid')",
                                              (self.now() - 86400,), 0)
                        self.store.set("gmail_cap", max(5, int(n * 0.8)))
                        self.store.set("gmail_cap_at", self.now())
                    days = 1 if res.status == "limit" else 2
                    self._pause(days, f"Gmail said: {res.code} {res.detail[:150]}")
                    break
                elif res.status == "auth":
                    self.notes.append("Gmail refused the login - check OUTREACH_GMAIL_APP_PASSWORD (it changes when the Google password changes)")
                    self.code = max(self.code, 2)
                    break
                elif res.status == "network":
                    self.notes.append(f"could not reach Gmail's sending server ({res.detail[:150]}) - trying again next run")
                    self.code = max(self.code, 2)
                    break
                else:
                    temp_failures += 1
                    if temp_failures >= 3:
                        self.notes.append(f"Gmail had temporary problems ({res.detail[:120]}) - trying again next run")
                        break
        finally:
            self.sender.close()
        self._check_bounce_rate()

    def _record(self, item: dict, msg, res) -> None:
        now, today = self.now(), self._today()
        lead, addr = item["lead"], item["email"]
        msgid = msg["Message-ID"]
        # "unknown": the connection dropped after Gmail was given the e-mail; it may have gone, so it counts as sent
        # (the thread moves on and it is never sent a second time).
        status = {"sent": "sent", "unknown": "sent", "invalid": "invalid"}.get(res.status, "failed")
        if res.status == "blocked":     # Gmail refused to send it (5.7.x): counted in the report, tried again later
            with self.store.tx():
                self.store.conn.execute("INSERT INTO sends(email,lead_key,step,msgid,sent_at,day,status,error) VALUES(?,?,?,?,?,?,?,?)",
                                        (addr, lead.key, item["step"], msgid, now, today, "blocked", f"{res.code} {res.detail}"[:300]))
            return
        if status == "failed":
            return       # nothing changed; the same e-mail is tried again in a later run
        fu = self.o["email"]["follow_up_days"]
        with self.store.tx():
            self.store.conn.execute("INSERT INTO sends(email,lead_key,step,msgid,sent_at,day,status,error) VALUES(?,?,?,?,?,?,?,?)",
                                    (addr, lead.key, item["step"], msgid, now, today, status, res.detail[:300] if not res.ok else None))
            if self.team is not None and item["kind"] == "new":
                self.team.sent(lead, addr, self.sender.address if self.sender else "", msgid, today, now)
            if status == "invalid":
                self.store.suppress(addr, "email", f"rejected by the mail server ({res.code})", "bounce")
                if item["thread"] is None:
                    self.store.conn.execute("INSERT INTO threads(email,lead_key,lead_id,business,domain,stage,step,updated_at) "
                                            "VALUES(?,?,?,?,?,?,?,?)", (addr, lead.key, lead.lead_id, lead.business,
                                                                        email_domain(addr), "bounced", 0, now))
                else:
                    self.store.conn.execute("UPDATE threads SET stage='bounced', next_due=NULL, updated_at=? WHERE email=?", (now, addr))
                self.stats["bounces"] += 1
                self._set_status(lead, STATUS_BOUNCED)
                return
            if item["thread"] is None:
                next_due = now + fu[0] * 86400 if fu else None
                self.store.conn.execute(
                    "INSERT INTO threads(email,lead_key,lead_id,business,domain,stage,step,subject,msgids,first_sent,last_sent,next_due,updated_at,offer) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (addr, lead.key, lead.lead_id, lead.business, email_domain(addr), "active" if fu else "completed", 1,
                     msg["Subject"], jdump([msgid]), now, now, next_due, now, T.offer_name(lead, self.o)))
                self.stats["new"] += 1
                self._set_status(lead, STATUS_EMAILED)
            else:
                t = item["thread"]
                step = t["step"] + 1
                ids = self.store.msgids(t) + [msgid]
                more = step - 1 < len(fu)        # follow-ups sent so far = step - 1
                next_due = (t["first_sent"] + fu[step - 1] * 86400) if more else None
                self.store.conn.execute("UPDATE threads SET step=?, msgids=?, last_sent=?, next_due=?, stage=?, updated_at=? WHERE email=?",
                                        (step, jdump(ids), now, next_due, "active" if more else "completed", now, addr))
                self.stats["followups"] += 1
                self._set_status(lead, STATUS_FOLLOWUP.format(n=step - 1))

    def _pause(self, days: int, reason: str) -> None:
        local = self._local()
        until = (local + timedelta(days=days)).replace(hour=0, minute=5, second=0, microsecond=0)
        self.store.set("paused_until", until.timestamp())
        self.store.set("pause_reason", reason)
        self.notes.append(f"SENDING PAUSED until {until.strftime('%Y-%m-%d %H:%M')}: {reason}")
        self.code = max(self.code, 2)

    def _outdated_bounce_pause(self, reason: str) -> bool:
        """A pause "bounce rate 8/113 ..." that the bounce brake's settings now would not make (or one of the
        version before 13 October, which judged 7 days without a fresh start)."""
        m = re.match(r"bounce rate (\d+)/(\d+)", reason)
        if not m:
            return False
        if not self.store.get("bounce_window_from"):
            return True
        e = self.o["email"]
        bad, sent = int(m.group(1)), int(m.group(2))
        return not (sent >= e["pause_min_sends"] and bad >= int(e.get("pause_min_bounces") or 1)
                    and bad / max(sent, 1) >= e["pause_bounce_rate"])

    def _bounce_window(self) -> tuple[int, int]:
        """(e-mails sent, bounced) over the last 7 days, but only since the last bounce pause ended: after a pause
        sending gets a fresh start, so it is judged again on what it sends from then on (at least pause_min_sends),
        not stopped again at once by the bounces that caused the pause."""
        since = max(self.now() - 7 * 86400, float(self.store.get("bounce_window_from", 0) or 0))
        sent = self.store.scalar("SELECT COUNT(*) FROM sends WHERE sent_at>=? AND status IN ('sent','invalid')", (since,), 0)
        bad = self.store.scalar("SELECT COUNT(*) FROM sends WHERE sent_at>=? AND status IN ('invalid','bounced')", (since,), 0)
        return sent, bad

    def _check_bounce_rate(self) -> None:
        e = self.o["email"]
        sent, bad = self._bounce_window()
        if sent >= e["pause_min_sends"] and bad >= int(e.get("pause_min_bounces") or 1) and \
                bad / max(sent, 1) >= e["pause_bounce_rate"]:
            if float(self.store.get("paused_until", 0) or 0) <= self.now():
                hours = float(e.get("bounce_pause_hours") or 12)
                until = self.now() + hours * 3600
                self.store.set("paused_until", until)
                self.store.set("pause_reason", f"bounce rate {bad}/{sent} is too high - check the e-mail addresses")
                self.store.set("bounce_window_from", until)       # judged afresh from when sending starts again
                self.notes.append(f"SENDING PAUSED until {fmt_local(self.cfg.tz, until)}: bounce rate {bad}/{sent} "
                                  "is too high - check the e-mail addresses")
                self.code = max(self.code, 2)

    def bounce_rate(self) -> str:
        sent, bad = self._bounce_window()
        return f"{100 * bad / sent:.1f}% ({bad}/{sent})" if sent else ""

    # ------------------------------------------------------------------ WhatsApp
    def _wa_row(self, lead: Lead, phone: str, reason: str) -> list:
        w = self.o["whatsapp"]
        ctx = T.context(lead, self.o, self.lang)
        tx = T.texts(self.lang)
        if reason == "opted_in":
            text = T.render(w.get("opted_in_message") or tx["whatsapp_opted_in"], ctx)
        elif w.get("same_as_email"):
            # The first e-mail's words, the business's name in them; the PDF follows in the chat (android/whatsapp.sh)
            # and the ending says how to stop the messages.
            ctx["attachment_note"] = tx.get("attachment_note", "")
            ctx["footer"] = T.render(w.get("footer") or tx.get("whatsapp_footer") or "{sender_business}", ctx)
            text = T.render(self.o["email"].get("first") or tx["first"], ctx)
        else:
            text = T.render(w.get("message") or tx["whatsapp_cold"], ctx)
        return [self._today(), lead.lead_id, lead.business, lead.category_label, lead.area, display_phone(phone),
                REASONS[reason], text, wa_link(phone, text), "", lead.key]

    def _wa_recent(self) -> str:
        """The first day whose queued WhatsApp messages still count as waiting (older ones without a result were
        deleted from the tab or never reached it)."""
        return (self._local() - timedelta(days=WA_STALE_DAYS)).date().isoformat()

    def _wa_cap(self, today: str) -> int:
        """Warm-up for a new WhatsApp number: start small and grow with the days the owner actually sent messages."""
        w = self.o["whatsapp"]
        # The days messages actually went out (the day each was first marked sent), not the days they were queued:
        # three days' messages sent in one go are one day of sending, so a catch-up does not speed up the warm-up,
        # and changing a result later (Sent -> Replied) is no day of sending. Messages marked before this was kept
        # (16 October 2026) count on the day they were queued, as before.
        marks = ",".join("?" * len(WA_SENT))
        sent_days = {r["day"] for r in self.store.q("SELECT day FROM wa_sent")}
        sent_days |= {r["queued_day"] for r in self.store.q(
            f"SELECT queued_day FROM wa WHERE queued_day!='' AND result IN ({marks}) "
            "AND phone NOT IN (SELECT phone FROM wa_sent)", WA_SENT)}
        days = len({d for d in sent_days if d and d < today})
        return min(w["max_per_day"], w["start_per_day"] + w["step"] * (days // w["step_every_days"]))

    def _whatsapp_queue(self) -> None:
        """Add today's batch of new numbers (today's limit). Messages not sent on earlier days stay in the queue and
        today's come on top (a day missed: two days' messages are waiting), up to max_waiting_days days' worth."""
        w = self.o["whatsapp"]
        if self.rules.cold_whatsapp != "manual_queue":
            return          # unsolicited messages need consent here: only people who said yes are queued (_queue_opted_in)
        today = self._today()
        cap = self._wa_cap(today)
        if not w["enabled"] or cap <= 0 or not self.leads:
            return
        pending = self.store.scalar("SELECT COUNT(*) FROM wa WHERE result='' AND reason!='opted_in' AND queued_day>=?",
                                    (self._wa_recent(),), 0)
        added_today = self.store.scalar("SELECT COUNT(*) FROM wa WHERE queued_day=? AND reason!='opted_in'", (today,), 0)
        most = cap * max(1, int(w.get("max_waiting_days") or 1))
        room = max(0, min(cap - added_today, most - pending))
        if room == 0:
            return
        sup = {r["value"] for r in self.store.q("SELECT value FROM suppression")}
        queued_phones = {r["phone"] for r in self.store.q("SELECT phone FROM wa")}
        # A lead is tried once; only when its number turned out not to be on WhatsApp is its next number tried.
        queued_leads = {r["lead_key"] for r in self.store.q("SELECT DISTINCT lead_key FROM wa WHERE result!='not_on_whatsapp'")}
        # E-mail covers leads with an address; WhatsApp reaches the others (and those whose e-mail sequence ended).
        emailing = {r["lead_key"] for r in self.store.q("SELECT DISTINCT lead_key FROM threads WHERE stage IN ('active','replied','opted_out')")}
        ended = {r["lead_key"] for r in self.store.q(
            "SELECT DISTINCT lead_key FROM threads WHERE stage IN ('completed','no_reply','bounced')")}
        # ... also those another Gmail account e-mailed without an answer (their status in the Leads tab says so)
        ended |= {ld.key for ld in self.leads if ld.status.strip().lower() in (STATUS_DONE.lower(), STATUS_BOUNCED.lower())}
        added = 0
        with self.store.tx():
            for lead in sorted(self.leads, key=self._score):
                if added >= room:
                    break
                if not lead.system_managed or lead.key in queued_leads or lead.key in emailing:
                    continue
                if any(x.lower() in sup for x in lead.emails):
                    continue
                if lead.emails and lead.key not in ended and self.o["email"]["enabled"]:
                    continue          # e-mail will reach this lead first (while e-mail is paused, WhatsApp may)
                # One number at a time: the WhatsApp number first, then mobiles, then (include_landlines) the rest;
                # the next one only once the owner marked the one before "Not on WhatsApp".
                choices = [(p, "listed") for p in lead.whatsapp]
                if w["include_mobiles"]:
                    choices += [(p, "mobile") for p in lead.mobiles() if p not in lead.whatsapp]
                if w.get("include_landlines"):
                    choices += [(p, "phone") for p in lead.other_phones() if p not in lead.whatsapp]
                for phone, reason in choices:
                    if phone in queued_phones or phone.lower() in sup:
                        continue
                    self.store.conn.execute("INSERT INTO wa(phone,lead_key,lead_id,business,reason,queued_day,result,updated_at) "
                                            "VALUES(?,?,?,?,?,?,?,?)", (phone, lead.key, lead.lead_id, lead.business, reason, today, "", self.now()))
                    self.wa_rows.append(self._wa_row(lead, phone, reason))
                    queued_phones.add(phone)
                    queued_leads.add(lead.key)
                    added += 1
                    break
        self.stats["wa_queued"] += added

    # ------------------------------------------------------------------ letters
    def _letters_enabled(self) -> bool:
        v = self.o["letters"].get("enabled", "auto")
        return self.rules.letters if v == "auto" else bool(v)

    def _sync_letters(self, sheet: OutreachSheet) -> None:
        """The owner's Result column of the Letters tab: sent / returned / interested / not interested."""
        if not self._letters_enabled():
            return
        for key, cell in sheet.read_letter_results():
            code = LETTER_CODES.get((cell or "").strip().lower(), "")
            row = self.store.one("SELECT result FROM letters WHERE lead_key=?", (key,)) if key else None
            if not code or row is None or row["result"] == code:
                continue
            self.store.conn.execute("UPDATE letters SET result=?, updated_at=? WHERE lead_key=?", (code, self.now(), key))
            lead = self.by_key.get(key)
            if code == "sent":
                self._set_status(lead, STATUS_LETTER_SENT)
            elif code == "interested":
                self._set_status(lead, STATUS_INTERESTED)
            elif code == "not_interested":
                self._suppress_lead(lead, "not interested (letter)", "letter")
                self._set_status(lead, STATUS_OPTED_OUT)

    def _letters_queue(self) -> None:
        """Today's letters: the first contact where e-mail needs consent (Germany; UK sole traders). Each lead
        gets at most one letter, never after an objection to advertising, and only with a postal address."""
        if not self._letters_enabled() or not self.leads:
            return
        per_day = int(self.o["letters"].get("per_day", 20))
        today = self._today()
        room = per_day - self.store.scalar("SELECT COUNT(*) FROM letters WHERE queued_day=?", (today,), 0)
        if room <= 0:
            return
        queued = {r["lead_key"] for r in self.store.q("SELECT lead_key FROM letters")}
        contacted = {r["lead_key"] for r in self.store.q("SELECT DISTINCT lead_key FROM threads")}
        sup = {r["value"] for r in self.store.q("SELECT value FROM suppression")}
        tpl = str(self.o["letters"].get("text") or "").strip() or T.texts(self.lang)["letter"]
        added = 0
        with self.store.tx():
            for lead in sorted(self.leads, key=self._score):
                if added >= room:
                    break
                if lead.key in queued or lead.key in contacted or not lead.system_managed:
                    continue
                if lead.status.strip().lower() not in ("", "new") or lead.objects_to_advertising:
                    continue
                if self.rules.cold_email == "companies_only" and lead.is_company:
                    continue        # a limited company can be e-mailed instead
                if any(v.lower() in sup for v in lead.emails + [p for p, _ in lead.phones] + lead.whatsapp):
                    continue
                street, postcode, city = split_address(lead.address, self.cfg["area"].get("name") or "")
                if not (street and (postcode or city)):
                    continue
                ctx = T.letter_context(lead, self.o, self.lang)
                text = T.render(tpl, ctx)
                self.store.conn.execute("INSERT INTO letters(lead_key,lead_id,business,queued_day,result,updated_at) "
                                        "VALUES(?,?,?,?,?,?)", (lead.key, lead.lead_id, lead.business, today, "", self.now()))
                self.letter_rows.append([today, lead.lead_id, lead.business, ctx["person"], street, postcode, city, text,
                                         ctx["demo_link"], "", lead.key])
                self._set_status(lead, STATUS_LETTER_QUEUED)
                added += 1
        self.stats["letters_queued"] += added

    # ------------------------------------------------------------------ sheet + owner
    def _outreach_rows(self) -> list[list]:
        order = {"replied": 0, "opted_out": 1, "active": 2, "completed": 3, "no_reply": 4, "bounced": 5, "stopped": 6}
        rows = []
        tz = self.cfg.tz
        for t in sorted(self.store.q("SELECT * FROM threads"), key=lambda r: (order.get(r["stage"], 9), -(r["last_sent"] or 0))):
            lead = self.by_key.get(t["lead_key"])
            stage = {"active": "Waiting for reply", "replied": f"Replied ({REPLY_LABEL.get(t['reply_kind'] or '', 'reply')})",
                     "opted_out": "Opted out", "completed": "All e-mails sent", "no_reply": "No reply after follow-ups",
                     "bounced": "Bounced (bad address)", "stopped": "Stopped (owner took over or removed)"}.get(t["stage"], t["stage"])
            phone = ""
            if lead:
                nums = lead.whatsapp + lead.mobiles() + [p for p, _ in lead.phones]
                phone = display_phone(nums[0]) if nums else ""
            rows.append([t["lead_id"] or "", t["business"] or "", lead.category_label if lead else "", lead.area if lead else "",
                         t["email"], stage, t["step"], fmt_local(tz, t["last_sent"]), fmt_local(tz, t["next_due"]),
                         t["reply_snippet"] or "", phone, t["lead_key"]])
        return rows

    def _write_sheet(self, sheet: OutreachSheet) -> None:
        tz = self.cfg.tz
        # What this run adds to the Sheet is kept in the memory until it is written: when the Sheet cannot be reached
        # at the end of a run (a DNS failure, Google busy), the next run writes it first (night hardening, 20 Dec 2026;
        # before, those replies, WhatsApp rows and Status cells were lost).
        pending = self.store.get("sheet_pending") or {}
        rows = []
        if self.new_replies:
            for r in self.new_replies:
                lead = r["lead"]
                phone_e164 = (lead.whatsapp + lead.mobiles() + [p for p, _ in lead.phones])[0] if lead and (lead.whatsapp or lead.phones) else ""
                chat = ""
                if r["kind"] == "positive" and phone_e164 and lead:
                    chat = wa_link(phone_e164, T.render(self.o["whatsapp"].get("opted_in_message")
                                                        or T.texts(self.lang)["whatsapp_opted_in"], T.context(lead, self.o, self.lang)))
                rows.append([fmt_local(tz, self.now()), r["lead_id"] or "", r["business"] or "", r["email"],
                             display_phone(phone_e164) if phone_e164 else "", REPLY_LABEL.get(r["kind"], r["kind"]),
                             snippet(r["text"], 1000), NEXT_STEP.get(r["kind"], ""), chat,
                             ads_library_link(r["business"] or "", self.cfg["campaign"].get("country", "IN")), r["lead_key"]])
        statuses = {k: v for k, v in (pending.get("statuses") or {}).items()
                    if k in self.by_key and self.by_key[k].system_managed}     # not over a Status the owner set since
        todo = {"replies": list(pending.get("replies") or []) + rows,
                "whatsapp": list(pending.get("whatsapp") or []) + list(self.wa_rows),
                "letters": list(pending.get("letters") or []) + list(self.letter_rows),
                "statuses": {**statuses, **self.status_updates}}
        self.store.set("sheet_pending", todo)
        sheet.rewrite("outreach", self._outreach_rows())
        sheet.rewrite("preview", self.preview)
        if self.live and (self.team is not None or self.qualifier is not None):
            from ..team import live as TEAM
            sheet.rewrite("team", TEAM.sheet_rows(self.store, tz, fmt_local, leads=self.by_key))
        for name in ("replies", "whatsapp", "letters"):
            if todo[name]:
                sheet.append(name, todo[name])
                todo[name] = []
                self.store.set("sheet_pending", todo)
        new_dnc = self.store.q("SELECT * FROM suppression WHERE in_sheet=0 ORDER BY added_at")
        if new_dnc:
            sheet.append("dnc", [[r["value"], r["reason"] or "", fmt_local(tz, r["added_at"]), r["source"] or ""] for r in new_dnc])
            self.store.conn.execute("UPDATE suppression SET in_sheet=1 WHERE in_sheet=0")
        sheet.set_lead_statuses(todo["statuses"])
        self.store.set("sheet_pending", {})

    def _ai_help(self, r) -> str:
        """The laptop's AI (localai.py, off on the tablet): how a person's reply reads and a reply the owner could
        send, added under it in the alert e-mail. It never changes what the robot decided; "" when it is off."""
        if r.get("kind") not in ("positive", "other") or not localai.enabled():
            return ""
        s = self.o.get("sender") or {}
        try:
            h = localai.reply_help(business=str(r.get("business") or ""), their_text=str(r.get("text") or ""),
                                   our_business=str(s.get("business") or ""), sender_name=str(s.get("name") or ""),
                                   offer=AI_OFFER, rules=AI_RULES, phone=str(s.get("phone") or ""))
        except Exception:  # noqa: BLE001 - the AI must never stop an e-mail run
            return ""
        return ("\n" + localai.describe(h)) if h else ""

    def _notify_owner(self) -> None:
        hot = [r for r in self.new_replies if r["kind"] in ("positive", "other")]
        if not (hot and self.live and self.sender):
            return
        # No alert address set: the alert goes to the outreach Gmail itself (its phone app shows it).
        to = str(self.o["sender"].get("notify_email") or "").strip() or self.sender.address
        lines = []
        for r in hot:
            lead = r["lead"]
            nums = (lead.whatsapp + lead.mobiles() + [p for p, _ in lead.phones]) if lead else []
            lines.append(f"- {r['business']} ({r['email']}) - {REPLY_LABEL.get(r['kind'])}\n  Phone: "
                         f"{display_phone(nums[0]) if nums else 'not listed'}\n  They wrote: {snippet(r['text'], 400)}"
                         + self._ai_help(r))
        body = ("New replies from your leads. Best next step: call them today.\n\n" + "\n\n".join(lines)
                + "\n\nAll replies are in the Replies tab of the Google Sheet.")
        subject = f"{len(hot)} new {'reply' if len(hot) == 1 else 'replies'} from leads - call them"
        res = self.sender.send(build_message(sender_name="Lead outreach", sender_addr=self.sender.address, to=to,
                                             subject=subject, body=body))
        self.sender.close()
        if not res.ok:
            self.notes.append(f"could not e-mail the reply alert to {to}: {res.status}")

    # ------------------------------------------------------------------ report
    def _report_row(self) -> list:
        local = self._local()
        s = self.stats
        used = self.store.scalar("SELECT COUNT(*) FROM sends WHERE day=? AND status IN ('sent','invalid')", (local.date().isoformat(),), 0)
        done = self.store.scalar("SELECT COUNT(*) FROM wa WHERE result!=''", (), 0)
        return [local.date().isoformat(), local.strftime("%H:%M"), "live" if self.live else "dry-run",
                getattr(self, "cap", ""), used, s["new"], s["followups"], s["positive"], s["negative"], s["other"],
                s["bounces"], self.bounce_rate(), s["wa_queued"], done, s["letters_queued"], "; ".join(self.notes)[:900]]

    def _rule_note(self) -> None:
        n = self.stats.get("not_emailed_by_rule", 0)
        if n:
            rule = self.rules.cold_email
            why = ("e-mail needs their prior consent here - they get a letter (Letters tab); set a lead's Status to "
                   "'Opted in' once it asks to hear from you" if rule == "consent_only" else
                   "only limited companies may be e-mailed without consent; sole traders/unknown get a letter")
            note = f"{n} leads not e-mailed ({country.active().name}: {why})"
            if note not in self.notes:
                self.notes.append(note)

    def _summary(self, status: str) -> dict:
        self._rule_note()
        if self.qualified_out:
            note = f"{self.qualified_out} business(es) skipped as a chain, franchise or larger firm (their website)"
            if note not in self.notes:
                self.notes.append(note)
        if self.team is not None and (self.team.stats["team"] or self.team.stats["standard"]):
            note = (f"agent team: {self.team.stats['team']} first e-mail(s) with a checked opening, "
                    f"{self.team.stats['standard']} with the standard one")
            if note not in self.notes:
                self.notes.append(note)
        return {"status": status, "mode": "live" if self.live else "dry-run", **self.stats,
                "daily_limit": getattr(self, "cap", None), "notes": self.notes}


def split_address(address: str, default_city: str = "") -> tuple[str, str, str]:
    """(street, postcode, city) from the Leads sheet's Address ("Friedrichstrasse 12, Berlin, 10117" from the open
    data, or "12, Friedrichstrasse, Mitte, Berlin, 10117" from OpenStreetMap)."""
    parts = [p.strip() for p in (address or "").split(",") if p.strip()]
    if not parts:
        return "", "", ""
    postcode = ""
    rest = []
    for p in parts:
        codes = country.postcodes(p)
        if codes and not postcode and len(p) <= 12:
            postcode = p.strip()
            continue
        rest.append(p)
    street = ""
    if rest:
        street = rest.pop(0)
        if street.isdigit() and rest:                # OpenStreetMap: house number first
            nr, street = street, rest.pop(0)
            street = f"{street} {nr}" if country.active().code == "DE" else f"{nr} {street}"
    city = ""
    for p in reversed(rest):
        if not any(ch.isdigit() for ch in p):
            city = p
            break
    return street, postcode, city or default_city
