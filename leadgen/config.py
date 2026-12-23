"""Campaign configuration (TOML) with defaults and validation.

Secrets never live in the config file. They come from environment variables:
  RQ_SHEET_ID                    Google spreadsheet id (or [sheets].spreadsheet_id)
  GOOGLE_SERVICE_ACCOUNT_JSON    service-account key JSON *content*
  GOOGLE_SERVICE_ACCOUNT_FILE    ...or a path to the key file
  GOOGLE_PLACES_API_KEY          optional official Places API key
"""
from __future__ import annotations

import copy
import os
import re
from datetime import date

try:
    import tomllib  # Python 3.11+
except ModuleNotFoundError:  # pragma: no cover
    import tomli as tomllib  # type: ignore


class ConfigError(ValueError):
    pass


DEFAULTS: dict = {
    "campaign": {"id": "campaign", "client": "", "timezone": "Europe/Berlin", "country": "DE",
                 "start_date": "", "language": "de", "region": "de", "lead_id_prefix": "RQ"},
    # The website crawler introduces itself with this name (robots.txt rules are read for it) and a page
    # where site owners can read who is crawling and how to object.
    "crawler": {"bot_name": "ReviewLeadBot", "contact_url": "https://github.com/dasravik444-cpu/review-leads"},
    "area": {"name": "", "aliases": [], "center": None, "radius_km": 25.0, "local_landline_prefixes": []},
    "plan": {"days": 30, "daily_target": 150, "order": "center_out", "min_cell_km": 1.0, "max_cell_km": 10.0,
             "split_threshold": 60, "finish_scheduled_part": True},
    "discovery": {"providers": ["gmaps", "places_api", "osm"], "max_pages": 3, "gmaps_interval_s": 4.0,
                  "gmaps_jitter_s": 3.0, "gmaps_variant": "gosom", "places_api_daily_cap": 30,
                  "places_api_monthly_cap": 900, "keep_outside_cell": True},
    "categories": [],
    "filters": {"exclude_chains": [], "exclude_name_words": [], "require_contact": True,
                "exclude_closed": True, "allow_unmatched_categories": False},
    "enrich": {"website": True, "max_pages_per_site": 6, "social_search": True,
               "social_kinds": ["instagram", "facebook", "linkedin"], "instagram_profile": True,
               "check_email_mx": True, "workers": 6, "search_interval_s": 4.5, "site_interval_s": 2.0,
               "api_enrich": True, "role_email_candidates": True, "email_hunt": True,
               # E-mail hunt extras: archived copies of sites that do not answer (Common Crawl, open data) and a
               # web search for a published address (search-engine result pages: off unless switched on).
               "email_archive": True, "email_search": False},
    # require_any: only leads with one of these contacts go to the sheet, e.g. ["email", "whatsapp"] (empty = every
    # lead). plan_tab / report_tab = "" leave that tab out (several cities sharing one sheet: see config/us/).
    "sheets": {"enabled": True, "spreadsheet_id": "", "leads_tab": "Leads", "plan_tab": "Plan",
               "report_tab": "Daily Report", "checkpoint_minutes": 20, "require_any": [],
               # require_presence: and their own website or an Instagram account (the India premium focus)
               "require_presence": []},
    "runtime": {"time_budget_minutes": 80, "use_curl_cffi": True, "safety_margin_minutes": 6},
    # open-data: only openly licensed data (Overture Maps, OpenStreetMap) + the businesses' own websites,
    #            crawled openly as a named bot. No scraping of Google Maps, search engines or Instagram.
    # standard:  also Google Maps and web search engines (more complete, but against Google's terms).
    "compliance": {"mode": "open-data"},
    "open_data": {"min_confidence": 0.4, "refresh_days": 30,
                  "exclude_codes": ["internet_cafe", "event_photography_service", "photographer", "party_supply_store",
                                    "hostel"]},
    # Outreach (python -m leadgen outreach): e-mail sequences from a free Gmail account + a WhatsApp send queue.
    "outreach": {
        "enabled": True,
        "mode": "dry-run",          # dry-run: plan + preview only | live: send (or repository variable OUTREACH_LIVE=true)
        "sender": {"name": "", "business": "", "phone": "", "city": "", "notify_email": "", "postal_address": "",
                   "website": ""},
        # What we offer, for the messages: e.g. "a one-time setup fee of $149, no subscription".
        "offer": "", "demo_url": "", "privacy_url": "",
        "email": {"enabled": True, "start_per_day": 15, "step": 5, "step_every_days": 3, "max_per_day": 40,
                  "max_per_run": 8, "min_gap_seconds": 75, "max_gap_seconds": 210,
                  "window_start": "10:00", "window_end": "18:30",
                  # around the window: follow-ups and what is left over; "" = none (owner, 19 Dec 2026)
                  "edge_start": "", "edge_end": "", "core_share": 1.0, "days": ["mon", "tue", "wed", "thu", "fri", "sat"],
                  "skip_dates": [], "follow_up_days": [3, 7], "include_unverified": False, "one_per_domain": True,
                  "pause_bounce_rate": 0.05, "pause_min_sends": 20, "max_bounces_per_day": 3, "run_budget_minutes": 35,
                  # plan: [[hours, e-mails], ...] then plan_then every [hours, e-mails] (leadgen/outreach/plan.py),
                  # instead of start_per_day/step; max_per_24h: never more from one account in any 24 hours
                  "plan": [], "plan_then": [], "max_per_24h": 450, "spread_minutes": 0,
                  # new_account_plan: instead of plan for a NEW Gmail account (a slower start), then plan_then
                  "new_account_plan": [],
                  # too many bounces: sending pauses this long, then starts afresh (judged on new e-mails only)
                  "bounce_pause_hours": 12, "pause_min_bounces": 3,
                  "subjects": [], "first": "", "follow_ups": [], "footer": "", "attachment": "",
                  # first_text_only: the first e-mail's words when it goes without the PDF (pdf_off_accounts until
                  # pdf_off_until, or  emails --no-pdf ); "" = the usual words
                  "first_text_only": "", "signal_offers": True, "pdf_off_accounts": [], "pdf_off_until": "",
                  # pdf_on_first: the PDF on first e-mails (false: only to those who say yes, with pdf_reply's words);
                  # first_cities: these cities' leads first (Lead ID prefix or a word of the area/address);
                  # skip_names: business names never e-mailed (on top of [filters] exclude_chains)
                  "pdf_on_first": True, "pdf_on_follow_ups": False, "pdf_on_yes": True, "pdf_reply": "", "first_cities": [], "skip_names": [],
                  # skip_inboxes: helpdesk inboxes never e-mailed; skip_name_words: names that are no fit (suppliers ...)
                  "skip_inboxes": [], "skip_name_words": []},
        # max_waiting_days: unsent messages of that many days stay waiting, each day's batch on top (1: one day's)
        "whatsapp": {"enabled": True, "start_per_day": 20, "step": 10, "step_every_days": 3, "max_per_day": 50,
                     "max_waiting_days": 1,
                     # include_landlines: also try the other phone numbers (after the mobiles), one at a time
                     # same_as_email: the first e-mail's words (with "footer", default: reply STOP to stop)
                     "include_mobiles": True, "include_landlines": False, "message": "", "opted_in_message": "",
                     "same_as_email": False, "footer": ""},
        # Postal letters (the first contact where cold e-mail is not allowed, e.g. Germany): a daily "Letters"
        # tab of addressed, personalised letters to print or hand to an online letter service.
        "letters": {"enabled": "auto", "per_day": 20, "text": ""},
        # Category keys to contact first when priorities are equal, e.g. ["restaurant", "cafe"].
        "boost_categories": [],
        "hooks": {}, "audience": {},
        "tabs": {"outreach": "Outreach", "preview": "Email Preview", "replies": "Replies", "whatsapp": "WhatsApp Queue",
                 "dnc": "Do Not Contact", "report": "Outreach Report", "letters": "Letters",
                 "team": "Agent Team"},
    },
}

OPEN_DATA_PROVIDERS = ("overture", "osm")
# Set from [crawler] when a config is loaded (set_bot); these defaults serve tools that run without one.
BOT_NAME = DEFAULTS["crawler"]["bot_name"]
BOT_UA = f"Mozilla/5.0 (compatible; {BOT_NAME}/2.0; +{DEFAULTS['crawler']['contact_url']})"


def set_bot(cfg) -> None:
    global BOT_NAME, BOT_UA
    c = cfg["crawler"]
    BOT_NAME = str(c.get("bot_name") or DEFAULTS["crawler"]["bot_name"]).strip()
    url = str(c.get("contact_url") or "").strip()
    BOT_UA = f"Mozilla/5.0 (compatible; {BOT_NAME}/2.0" + (f"; +{url})" if url else ")")


def _merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


class Config(dict):
    """Validated configuration (a dict with a few helpers)."""

    path: str = ""

    @property
    def tz(self) -> str:
        return self["campaign"]["timezone"]

    @property
    def categories(self) -> list[dict]:
        return [c for c in self["categories"] if c.get("enabled", True)]

    def category(self, key: str) -> dict | None:
        for c in self["categories"]:
            if c["key"] == key:
                return c
        return None

    def secret(self, name: str) -> str:
        return os.environ.get(name, "").strip()

    @property
    def open_data(self) -> bool:
        return self["compliance"]["mode"] == "open-data"

    @property
    def sheet_id(self) -> str:
        return self.secret("RQ_SHEET_ID") or str(self["sheets"].get("spreadsheet_id") or "").strip()

    def plan_fingerprint(self) -> dict:
        """Fields that define the geographic plan. Changing them requires an explicit re-plan."""
        a, p = self["area"], self["plan"]
        return {"center": [round(float(a["center"][0]), 5), round(float(a["center"][1]), 5)],
                "radius_km": float(a["radius_km"]), "days": p["days"], "min_cell_km": float(p["min_cell_km"]),
                "max_cell_km": float(p["max_cell_km"]), "split_threshold": int(p["split_threshold"]),
                "order": p["order"], "queries": [[c["key"], list(c["queries"])] for c in self.categories]}


def _read_toml(path: str) -> dict:
    try:
        with open(path, "rb") as fh:
            return tomllib.load(fh)
    except FileNotFoundError as exc:
        raise ConfigError(f"config file not found: {path}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"config file {path} is not valid TOML: {exc}") from exc


def load_config(path: str) -> Config:
    raw = _read_toml(path)
    # include = ["shared/categories.toml"]: shared settings (e.g. the business categories) that several
    # campaigns use; the campaign file's own values win. Paths are relative to the campaign file.
    merged: dict = {}
    for inc in raw.pop("include", []) or []:
        inc_path = inc if os.path.isabs(inc) else os.path.join(os.path.dirname(os.path.abspath(path)), inc)
        part = _read_toml(inc_path)
        cats = _merge_categories(merged.get("categories") or [], part.pop("categories", []) or [])
        merged = _merge(merged, part)
        if cats:
            merged["categories"] = cats
    own_categories = raw.get("categories") or []
    raw = _merge(merged, raw)
    if merged.get("categories"):
        # Categories listed in the campaign itself adjust shared ones with the same key (e.g. enabled = false)
        # or add new ones.
        raw["categories"] = _merge_categories(merged["categories"], own_categories)
    cfg = Config(_merge(DEFAULTS, raw))
    cfg.path = path
    validate(cfg)
    apply_compliance(cfg)
    activate(cfg)
    return cfg


def _merge_categories(shared: list, own: list) -> list:
    out = [dict(c) for c in shared]
    keys = {c.get("key"): i for i, c in enumerate(out)}
    for c in own:
        if c.get("key") in keys:
            out[keys[c["key"]]] = {**out[keys[c["key"]]], **c}
        else:
            out.append(dict(c))
    return out


def activate(cfg: Config) -> None:
    """Point the country-specific parts of the pipeline at this campaign (words, domains, rules, bot name)."""
    from . import country

    country.use(cfg)
    set_bot(cfg)


def apply_compliance(cfg: Config) -> None:
    """Shape the pipeline to the chosen compliance mode.

    open-data (default): only openly licensed data (Overture, OpenStreetMap) + the businesses' own
        websites, crawled as a named bot. No Google, no search engines, no Instagram. Fully within terms.
    hybrid: the same open-data discovery (reliable, complete) PLUS web-search and Instagram enrichment
        for richer contacts (grey-area terms; no Google Maps scraping).
    standard: adds Google Maps and web-search scraping (uses [discovery].providers as written).
        More complete, but against Google's terms of service - the owner's explicit opt-in.
    """
    override = os.environ.get("RQ_MODE", "").strip()
    if override in ("open-data", "hybrid", "standard"):
        cfg["compliance"]["mode"] = override
    mode = cfg["compliance"]["mode"]
    if mode == "open-data":
        cfg["discovery"]["providers"] = list(OPEN_DATA_PROVIDERS)
        cfg["enrich"]["social_search"] = False        # no scraping of search engines
        cfg["enrich"]["instagram_profile"] = False    # no scraping of Instagram
        cfg["runtime"]["use_curl_cffi"] = False        # no browser disguise: we crawl as a named bot
    elif mode == "hybrid":
        # Open-data discovery, but enrichment (website + web search for socials + Instagram) stays on.
        cfg["discovery"]["providers"] = list(OPEN_DATA_PROVIDERS)
    # standard: leave [discovery].providers and [enrich] exactly as written in the config.


def _outreach_errors(o: dict) -> list[str]:
    import re

    errors = []
    if o.get("mode") not in ("dry-run", "live"):
        errors.append('outreach.mode must be "dry-run" or "live"')
    e = o["email"]

    def int_in(name, lo, hi):
        v = e.get(name)
        if not isinstance(v, int) or isinstance(v, bool) or not lo <= v <= hi:
            errors.append(f"outreach.email.{name} must be a whole number {lo}..{hi}")

    int_in("start_per_day", 1, 200)
    int_in("step", 0, 50)
    int_in("step_every_days", 1, 30)
    int_in("max_per_day", 1, 400)      # a free Gmail account allows ~500/day; stay well below
    int_in("max_per_run", 1, 50)
    int_in("max_per_24h", 1, 480)      # Gmail stops a free account for a day at about 500 (follow-ups count)
    int_in("run_budget_minutes", 5, 55)
    plan_ok = all(isinstance(b, list) and len(b) == 2 and all(isinstance(x, (int, float)) and not isinstance(x, bool)
                  and x > 0 for x in b) for b in (e.get("plan") or []) + (e.get("new_account_plan") or [])
                  + ([e["plan_then"]] if e.get("plan_then") else []))
    if not plan_ok:
        errors.append("outreach.email.plan and new_account_plan must be lists of [hours, e-mails] pairs (plan_then "
                      "one such pair)")
    int_in("max_bounces_per_day", 1, 50)
    int_in("pause_min_sends", 1, 1000)
    try:
        if not 20 <= float(e["min_gap_seconds"]) <= float(e["max_gap_seconds"]) <= 3600:
            errors.append("outreach.email gaps must satisfy 20 <= min_gap_seconds <= max_gap_seconds <= 3600")
    except (TypeError, ValueError):
        errors.append("outreach.email gaps must be numbers")
    times = []
    for name in ("window_start", "window_end"):
        m = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)", str(e.get(name, "")))
        if not m:
            errors.append(f"outreach.email.{name} must be HH:MM")
        else:
            times.append(int(m.group(1)) * 60 + int(m.group(2)))
    if len(times) == 2 and times[0] >= times[1]:
        errors.append("outreach.email.window_start must be before window_end")
    if len(times) == 2 and (e.get("edge_start") or e.get("edge_end")):
        edges = [re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)", str(e.get(k) or e[w]))
                 for k, w in (("edge_start", "window_start"), ("edge_end", "window_end"))]
        if not all(edges) or not (int(edges[0].group(1)) * 60 + int(edges[0].group(2)) <= times[0]
                                  and times[1] <= int(edges[1].group(1)) * 60 + int(edges[1].group(2))):
            errors.append("outreach.email.edge_start/edge_end must be HH:MM around window_start/window_end")
    try:
        if not 0.5 <= float(e.get("core_share", 1.0)) <= 1.0:
            errors.append("outreach.email.core_share must be between 0.5 and 1.0")
    except (TypeError, ValueError):
        errors.append("outreach.email.core_share must be a number")
    if not set(e.get("days") or []) <= {"mon", "tue", "wed", "thu", "fri", "sat", "sun"} or not e.get("days"):
        errors.append("outreach.email.days must list days like [\"mon\", \"tue\"]")
    f = e.get("follow_up_days")
    if not (isinstance(f, list) and len(f) <= 5 and all(isinstance(x, int) and 1 <= x <= 60 for x in f)
            and f == sorted(set(f))):
        errors.append("outreach.email.follow_up_days must be increasing whole days 1..60 (at most 5), e.g. [3, 7]")
    if not 0 < float(e.get("pause_bounce_rate", 0)) < 1:
        errors.append("outreach.email.pause_bounce_rate must be between 0 and 1")
    w = o["whatsapp"]
    if "daily_cap" in w:
        errors.append("outreach.whatsapp.daily_cap was replaced by start_per_day / step / step_every_days / max_per_day")
    for name, lo, hi in (("start_per_day", 0, 200), ("step", 0, 50), ("step_every_days", 1, 30), ("max_per_day", 0, 200)):
        v = w.get(name)
        if not isinstance(v, int) or isinstance(v, bool) or not lo <= v <= hi:
            errors.append(f"outreach.whatsapp.{name} must be a whole number {lo}..{hi}")
    from .outreach.templates import unknown_placeholders

    texts = [("email.subjects", s) for s in e.get("subjects") or []] + [("email.first", e.get("first") or "")]
    texts += [("email.first_text_only", e.get("first_text_only") or ""), ("email.pdf_reply", e.get("pdf_reply") or "")]
    texts += [("email.follow_ups", s) for s in e.get("follow_ups") or []] + [("email.footer", e.get("footer") or "")]
    texts += [("whatsapp.message", w.get("message") or ""), ("whatsapp.opted_in_message", w.get("opted_in_message") or ""),
              ("whatsapp.footer", w.get("footer") or "")]
    lt = o.get("letters") or {}
    texts += [("letters.text", lt.get("text") or ""), ("offer", o.get("offer") or "")]
    if lt.get("enabled", "auto") not in ("auto", True, False):
        errors.append('outreach.letters.enabled must be "auto", true or false')
    v = lt.get("per_day", 20)
    if not isinstance(v, int) or isinstance(v, bool) or not 0 <= v <= 500:
        errors.append("outreach.letters.per_day must be a whole number 0..500")
    texts += [(f"hooks.{k}", v) for k, v in (o.get("hooks") or {}).items()]
    for where, text in texts:
        bad = unknown_placeholders(str(text))
        if bad:
            errors.append(f"outreach.{where} uses unknown placeholder(s) {sorted(bad)}")
    return errors


def validate(cfg: Config) -> None:
    errors = []
    c = cfg["campaign"]
    from .country import SUPPORTED

    if str(c.get("country", "")).upper() not in SUPPORTED:
        errors.append(f"campaign.country '{c.get('country')}' is not supported (use one of: {', '.join(SUPPORTED)})")
    else:
        c["country"] = str(c["country"]).upper()
    if not re.fullmatch(r"[A-Za-z]{1,6}", str(c.get("lead_id_prefix") or "")):
        errors.append("campaign.lead_id_prefix must be 1-6 letters, e.g. \"RQ\"")
    try:
        from .util import get_tz

        get_tz(c["timezone"])
    except Exception:
        errors.append(f"campaign.timezone '{c['timezone']}' is not a known time zone")
    if c.get("start_date"):
        try:
            date.fromisoformat(str(c["start_date"]))
        except ValueError:
            errors.append("campaign.start_date must be YYYY-MM-DD")
    area = cfg["area"]
    center = area.get("center")
    if not (isinstance(center, list) and len(center) == 2 and all(isinstance(x, (int, float)) for x in center)):
        errors.append("area.center must be [latitude, longitude]")
    elif not (-90 <= center[0] <= 90 and -180 <= center[1] <= 180):
        errors.append("area.center is outside valid latitude/longitude ranges")
    try:
        r = float(area["radius_km"])
        if not 0.5 <= r <= 300:
            errors.append("area.radius_km must be between 0.5 and 300")
    except (TypeError, ValueError):
        errors.append("area.radius_km must be a number")
    sh = cfg["sheets"]
    if not str(sh.get("leads_tab") or "").strip():
        errors.append("sheets.leads_tab must not be empty")
    bad = [k for k in (sh.get("require_any") or []) if k not in ("email", "whatsapp", "phone", "instagram")]
    if bad:
        errors.append(f"sheets.require_any: unknown contact kinds {bad} (use email, whatsapp, phone, instagram)")
    bad = [k for k in (sh.get("require_presence") or []) if k not in ("website", "instagram")]
    if bad:
        errors.append(f"sheets.require_presence: unknown kinds {bad} (use website, instagram)")
    p = cfg["plan"]
    if not (p["days"] == "auto" or (isinstance(p["days"], int) and 1 <= p["days"] <= 365)):
        errors.append("plan.days must be an integer 1..365 or \"auto\"")
    if not (p["daily_target"] == "auto" or (isinstance(p["daily_target"], int) and 1 <= p["daily_target"] <= 5000)):
        errors.append('plan.daily_target must be an integer 1..5000 or "auto"')
    if p["order"] not in ("center_out", "dense_first", "as_planned"):
        errors.append("plan.order must be center_out, dense_first or as_planned")
    if not 0.3 <= float(p["min_cell_km"]) <= float(p["max_cell_km"]) <= 50:
        errors.append("plan cell sizes must satisfy 0.3 <= min_cell_km <= max_cell_km <= 50")
    keys = set()
    if not cfg["categories"]:
        errors.append("at least one [[categories]] entry is required")
    for i, cat in enumerate(cfg["categories"]):
        k = cat.get("key")
        if not k or not isinstance(k, str):
            errors.append(f"categories[{i}] needs a key")
            continue
        if k in keys:
            errors.append(f"duplicate category key '{k}'")
        keys.add(k)
        if not cat.get("queries") or not all(isinstance(q, str) and q.strip() for q in cat["queries"]):
            errors.append(f"category '{k}' needs a non-empty list of queries")
        cat.setdefault("label", k.replace("_", " ").title())
        cat.setdefault("match", [])
        cat.setdefault("osm", [])
        cat.setdefault("overture", [])
        cat.setdefault("enabled", True)
    for prov in cfg["discovery"]["providers"]:
        if prov not in ("gmaps", "places_api", "osm", "overture"):
            errors.append(f"unknown discovery provider '{prov}'")
    if cfg["compliance"]["mode"] not in ("open-data", "hybrid", "standard"):
        errors.append('compliance.mode must be "open-data", "hybrid" or "standard"')
    if not isinstance(cfg["enrich"]["workers"], int) or not 1 <= cfg["enrich"]["workers"] <= 16:
        errors.append("enrich.workers must be 1..16")
    if not 5 <= float(cfg["runtime"]["time_budget_minutes"]) <= 340:
        errors.append("runtime.time_budget_minutes must be 5..340")
    errors += _outreach_errors(cfg["outreach"])
    if errors:
        raise ConfigError("invalid configuration:\n  - " + "\n  - ".join(errors))
