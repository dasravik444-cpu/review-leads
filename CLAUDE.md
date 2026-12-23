# Working on this repository (read first)

The owner runs this robot - **AR** (Aurenflow India; Aurenflow International's robot is WR) - on an Android device in
Termux and talks to you from their phone. Every command also works with  ar  in front ( ar  alone = robot status,
ar help  lists them; android/setup.sh writes it). They are not a programmer: give exact commands to type, one per line, and say what each does.

## One robot, two devices: the tablet and the phone

- The robot normally runs on the owner's **Android tablet** (Termux + proot Ubuntu `review-leads`, next to Plant
  Parlour). From **16 October 2026 for about 3-4 days** it runs on the owner's **phone** instead (the owner travels).
- **Only one device may run it at a time** (two would e-mail the same businesses and go over Gmail's limit). The
  memory moves with it: `robot off` + `move out` on one device (scripts/move.py writes
  `review-leads-move.zip` into Download and keeps that device's robot off), Quick Share, then `move in` +
  `check` + `robot on` on the other.
- **Never make a change that makes it harder to switch back to the tablet.** Every change must work the same on the
  tablet and the phone: same scripts (android/*.sh, scripts/*), same commands, same data layout (data/*.sqlite,
  settings.txt, secrets/), no step that only one of them has. When the owner says they are back on the tablet, the
  way back is: phone `robot off`, `move out`, Quick Share; tablet `update`, `move in`, `check`, `robot on`. Check
  that this still works (tests/test_move.py) before every push.
- Do not ask the owner to change anything on the tablet while the phone runs the robot.

## How the owner wants to work

- Don't make things up, don't guess: check the code, test it, and ask when something is really theirs to decide.
- Test before pushing (`python -m pytest -q`; `ruff check --select F,E9 .`); push straight to `main`; no pull
  request unless asked; no model names in commits.
- Never ask for the Gmail app passwords, the Google key file or other secrets in chat: the owner types them into
  `settings` / copies the key with `getkey`.
- Never put the owner's phone number or address in this (public) repository: only their own PDF copy carries it
  (built locally, gitignored, sent to them as a file).
- Lead search and outreach never run on GitHub Actions; never route around a blocked network request.
- Give short live updates while working; tell plainly what works, what was tested and what is still a risk.

## The business, as of 16 October 2026

- Market India (MARKET=in): premium cafés, restaurants, bars, salons and gyms; since 1 December 2026 also every
  kind of business that buys ad campaigns (bakeries, hotels, garages, pet services, entertainment, boutiques,
  coaching & classes, real estate, furniture & interiors, fashion, events) - clinics and dentists stay with the
  medical clinic robot. Bengaluru first, then Kolkata, Chennai, Delhi, Mumbai (config/in/fleet.toml).
- We run ad campaigns too (WhatsApp, Facebook & Instagram, Google): the PDF says so at the top.
- The relaunch (Ravik, 11 December 2026; goal 5% replies, aim 10%): the first e-mail is short (<90 words), local, one
  offer, NO PDF, ending "Shall I send the 2-page overview?" (config/in/_base.toml first_text_only, pdf_on_first =
  false); the PDF goes only to those who say yes (engine _send_overview, pdf_reply). Follow-ups on day 4 and 9, one
  new fact each. Skipped: chains/big brands ([filters] exclude_chains), suppliers etc. (skip_name_words), helpdesk
  inboxes (skip_inboxes); a named owner and his own address first; Kolkata first (first_cities). Desk answers and
  replies within 2 minutes are automatic. Volume is ON HOLD: no change to plan / max_per_24h until Ravik decides.
- Two Gmail accounts: das.ravik002 (1) and das.ravik008 (2, since 29 November; das.ravik003 was locked). Since 2
  December 2026 (Gmail put das.ravik002's mails in the owner's spam folder) each sends at most 100 e-mails a day,
  evenly (config/in/_base.toml), follow-ups included (das.ravik008 less, below Gmail's own limit). The bounce brakes
  stop a bad batch (12% of 60+), not a normal day.
- No prices anywhere a business sees them (e-mails, WhatsApp) since 15 October 2026. The one exception, since 1
  December 2026 (the owner): the PDF's ad budget, "Ads from just Rs 5,000 a month" (about Rs 250 a day on 20 open
  days, paid straight to Google or Meta; our service quoted separately), like the medical clinic robot's brochure.
- The PDF is a copy of Aurenflow International's latest brochure (worldreach build_ads_brochure.py / brochure-ads.json,
  "perf-first": page 1 a lead-generation proposal, page 2 the automation) - the owner, 1 December 2026: only the
  price (Rs) and AR's Gmail differ. marketing/build_brochure.py + brochure-in.json -> pitch-in.pdf; the owner's copy
  with the number is Aurenflow-AR-India-vN.pdf (raise N for every new version;  import  takes it from Download).
- AR e-mails the owner (OUTREACH_NOTIFY_EMAIL, das.ravik444) by itself (scripts/robot.py owner_checks, since 1 December
  2026): a Gmail account that sent nothing for 3 hours (the night's lead search excepted), "it had stopped for a
  while" after Android closed it, and at 8 AM India time the last 24 hours: sent, delivered, replies, positive
  replies (with who), per Gmail account, Gmail blocks (5.7.x) apart from dead addresses, and the 7-day reply rate
  against 5% (none by 9 = AR or the tablet is down).
  ROBOT_ALERTS / ROBOT_DAILY_REPORT = no switch them off, ROBOT_ALERT_HOURS changes the 3 hours.  ar mail  sends
  the 24-hour report at once and prints where it went (a test).
- The PDF: by e-mail only to those who say yes (since 11 December 2026); still in every WhatsApp chat.
- WhatsApp is sent by hand from the device (`whatsapp`, 7 AM - 9 PM); missed days pile up (up to 7 days' worth).

## The upgrade for the laptop (17 Dec 2026)

The owner asked to bring every outreach robot to the same level as WorldReach (targets: 10 clients by 24 Dec 2026,
5-10% replies per robot). Built on the `laptop` branch, nothing on `main` changed:
- The lead finder notes what each website shows (online booking incl. EazyDiner/Dineout/District/Practo/Urban
  Company..., a chat incl. WhatsApp links, a review tool, or none seen after 2+ pages).
- The first e-mail ({seen_intro} {offer_line} in config/in/_base.toml first_text_only) says what was seen and offers
  what fits: no online booking (salons, gyms, garages, pets, real estate, classes, events, hotels) -> an assistant
  that answers calls and WhatsApp and books; runs ads -> instant WhatsApp replies to every enquiry; no website -> a
  website. No signal: exactly the words before. Never a claim without its signal, no prices.
  [outreach.email] signal_offers = false switches it off.
- threads.offer recorded; the 8 AM report shows "Replies by offer, last 30 days".
- Up to 10 Gmail accounts: OUTREACH_GMAIL_ADDRESS_2 ... _10 (+ _APP_PASSWORD_n) in settings.txt, nothing else.
- SENDING_PLAN=safe in settings.txt: about 35 a day per account (10, 20, 30 a day for a new one), at most 40 in 24
  hours (engine.SAFE_PLAN). Empty = the plan in config/in/_base.toml (100 a day). Volume stays the owner's call.
- On the laptop the night's lead search runs 60 minutes longer and the e-mail hunt 60 minutes.
- Sending hours (Ravik, 18-19 December 2026), India time, Monday to Saturday: about 72% of the e-mails 9 AM - 5 PM
  (core_share), follow-ups and leftovers 7-9 AM and 5-8 PM (edge_start/edge_end), never at night; max_per_24h unchanged
  (config/in/_base.toml and leadgen/market.py email_hours/email_days, kept the same). WhatsApp hours unchanged.
- Volume, PDF and follow-ups (owner, 21 Dec 2026, replacing the 2 Dec "100 a day" and the 20 Dec "PDF on every
  e-mail"): each Gmail account at most 30 to 50 cold e-mails a day, follow-ups included (plan 25 every 12 hours,
  max_per_24h 50; a new account 30, 40, 50); no own domain or Google Workspace for now; NO PDF on the first e-mail
  (pdf_on_first = false, it asks "Shall I send the 3-page overview?"), the v5 brochure on the follow-ups
  (pdf_on_follow_ups, which say it is attached); every business its first follow-up 3 to 5 days later: due follow-ups
  first (the 5-day window closing soonest first), and new businesses only as many as leave room for the follow-ups
  owed in the next days (engine._room_for_new). The same on WorldReach / Intl 2 / Intl 3.
- Volume (owner, 22-23 Dec 2026, replacing 30 to 50): at least 100 a day per Gmail account, reached slowly without
  bans. Older accounts 60, 70, 80, 90, then 100 a day (plan / plan_then, max_per_24h 100); a new account 6, 8, 10, 15,
  20, 30 ... 90, then 100 (new_account_plan). engine._health_cap: an account whose bounces come close to the brake
  (80% of pause_bounce_rate) sends no more than its best recent day; Gmail's own limit (gmail_cap) still holds.
- The agent team live (owner, 23 Dec 2026: "Agent team on AR, WorldReach, Intl 2 and Intl 3, running live: researcher,
  qualifier (chain filter already live), writer for the opening only, and the checker gating every e-mail. If an opening
  fails the check, the standard e-mail goes out. Qwen writes openings while the Gemini key is refused"): settings.txt
  TEAM=yes switches on leadgen/team/live.py, QUALIFIER=yes leadgen/outreach/qualify.py (both ported from WorldReach). For a first e-mail the
  researcher takes one checked fact from the business's own website, the writer makes ONE opening sentence of it, and
  the checker (rules plus the laptop's model) must pass it; otherwise the standard e-mail goes. When the standard
  opening is the SEEN sentence the offer depends on, it stays and the team's sentence goes in front of it. Greeting,
  offer, question, signature, footer, follow-ups and every daily limit are unchanged. A time budget per run (420 s, 12
  openings) keeps sending on time. Everything is logged in table team_log and the Sheet tab "Agent Team" (India Agent Team, one per account): fit decision, fact, sentence, page, opening sent or why the standard went, and sent/bounced/replied.
- Spare places to new businesses (owner, 23 Dec 2026: "minimum 100 per day" for each robot; "Yes, push and go live" to
  "once today's due follow-ups are out, each mailbox fills its spare places with new businesses"): _room_for_new also
  allows today's limit minus today's sends minus the follow-ups due by the end of today, so a mailbox is no longer idle
  while its follow-ups fall due on later days; follow-ups owed later may go a day or two after their 3-5 day window.
  Daily limits, the climb to 100, bounce pauses and Gmail refusals are unchanged.
