# Running everything on your own computer (free)

The lead search, the e-mail hunt and the e-mails run on your own computer. GitHub only stores the code.

**Why not on GitHub any more?** GitHub's terms allow its free Actions computers only for building, testing and
deploying the software in a repository, not for other work such as searching the web for leads or sending
e-mails. After the 30-city run on 8 October, GitHub blocked Actions for the account ("owner invocation blocked").
Running it again there could get the whole GitHub account suspended. So the timers on GitHub are switched off.
Your own computer is free, and websites block a home internet connection much less than GitHub's computers.

## Android tablet or phone (about 30 minutes, once)

You type a few short commands into **Termux**, a free terminal app. Termux holds a small Ubuntu Linux in which the
robot runs exactly as on a computer.

**Step 1 – Install Termux.** In the tablet's browser open
[f-droid.org/packages/com.termux](https://f-droid.org/packages/com.termux/) → scroll to the newest version →
**Download APK** → open the downloaded file → if Android asks, allow installing apps from your browser →
**Install** → **Open**. (Termux recommends this F-Droid version.)

**Step 2 – One paste sets up everything.** In Termux, paste this line (long-press the black screen → **Paste**)
and press Enter:

```
curl -fsSL https://raw.githubusercontent.com/dasravik444-cpu/review-leads/main/android/setup.sh | bash
```

When Android asks whether Termux may access files, tap **Allow**. Wait 10-20 minutes until it says
**Done**. (If it stops with a question, press Enter. If it stops with an error, for example because the internet
dropped for a moment, paste the same line again: it carries on from where it stopped.) It downloads from Termux's
own server, installs only what the robot needs, and puts the robot in its own small Ubuntu named `review-leads`:
anything else you have in Termux stays as it is.

**Step 3 – Your Google key file.** It is the `.json` file you downloaded from Google Cloud during setup, in the
tablet's Download folder. (No longer there? Download a new one: [console.cloud.google.com](https://console.cloud.google.com)
→ project `review-leads` → search **Service accounts** → `sheet-writer` → **Keys** → **Add key** → **Create new
key** → **JSON** → **Create**.) Then type in Termux:

```
getkey
```

It takes only keys of the Google Cloud project `review-leads` (file names starting with `review-leads-`); keys of
your other business in the Download folder are left alone, and copies an older `getkey` took are removed.

**Step 4 – Your settings.** Type `settings`. A simple text editor opens. Move with the arrow keys in the key row
above the keyboard and type (or paste: long-press → Paste) after each `=`:
`RQ_SHEET_ID`, `OUTREACH_GMAIL_APP_PASSWORD`, `OUTREACH_SENDER_PHONE`, `OUTREACH_POSTAL_ADDRESS` (the table in the
Windows part below says what each one is). Save: tap **CTRL**, then the letter **o**, then Enter. Close: **CTRL**,
then **x**.

**Step 5 – Test.** Type `check`. The first time it installs what it needs (about 5 minutes). Look for
**`[OK] Google Sheet reachable`** and **`Gmail login OK`**.

If it says **`[FAIL] Google Sheet access ... HTTP 403`**, the Sheet does not let that Google key in. The line
`[OK] Google service-account key set - …@….iam.gserviceaccount.com` shows the key's address: open the Sheet →
**Share** → paste the address → **Editor** → untick **Notify people** → **Share**, then `check` again. (Still 403?
Then `RQ_SHEET_ID` is probably another Sheet's: fix it with `settings`.)

**Step 6 – Switch the robot on.** Type `robot on`. From then on it works by itself, every day. It works on India
unless `settings` says `MARKET=us`; each market has its own cities, its own tabs in the Sheet ("India Leads",
"India Outreach", "India WhatsApp Queue" ...) and its own memory of e-mails, so the two never mix:

| When (India time) | India (the default) | US (`MARKET=us`) |
|---|---|---|
| newest version (kept only if it starts cleanly) | 06:30 | 11:00 |
| e-mails: first e-mails with the PDF, follow-ups, replies and bounces; fills the WhatsApp Queue | every hour 07:05 - 19:05, Monday to Saturday (sending stops at 20:00), about 72% of the e-mails 9 AM - 5 PM, by the sending plan | every hour 09:35 - 15:35 Chicago time, Monday to Friday (20:05 - 02:05 India time; from 1 November 21:05 - 03:05) |
| lead search: the city whose campaign is under way (else the next one), then 30 minutes of e-mail hunt (Austin gave 2,171 businesses) | 01:00 (at night, so the new leads are in the Sheet before the 7 AM e-mails), up to 3 hours (about 1,000 businesses a day; it stops sooner when the day's share is done) | 13:00, 1 hour |
| an hour more of e-mail hunt for businesses of earlier cities that still have no e-mail | 04:30 | 17:30 |
| a backup of its memory into the tablet's Documents folder (`review-leads-backup`, last 7 days) | 00:30 | 00:30 |

India: a business goes into the Sheet with an e-mail, WhatsApp or phone number **and** its own website or Instagram
(the premium focus). US: every business with an e-mail, WhatsApp or phone number.

**India's lead campaign, city by city** (`config/in/fleet.toml`): Bengaluru, Kolkata, Chennai, Delhi, Mumbai, then
the other 11. The robot stays on a city every evening until its campaign is finished, then takes the next one:
Bengaluru is a 7-day campaign (all its cafés, restaurants, bars, salons and gyms spread over 7 evenings); the other
cities take about 1,000 businesses a day, as many days as that needs (a city with 20,000 takes about 20 days).
`robot status` shows the campaign under way: which day, how much of the city is searched, and how many businesses of
these kinds the open map data has there. `ROBOT_LEAD_MINUTES=240` in `settings` gives the lead search more time.

**How many e-mails a day.** India follows your sending plan (11 October 2026), for each Gmail account, counted from
its first e-mail run after the update: 50 in the first 6 hours, 75 in the next 6, then 100, 100 (325 in the first
24 hours); 100 and 120 in the next two 12 hours; 125 and 150 in the two after; then 200 every 12 hours (400 a day).
Follow-ups count in these numbers. With two Gmail accounts each sends this much (twice the e-mails in all, each to
its own businesses). The robot sends every hour from 07:05 to 19:05 (most of it 9 AM - 5 PM), Monday to Saturday, each hour's e-mails spread evenly over 45 minutes
(17 e-mails: one every 2.5 minutes or so), never closer than one minute apart from one account; the runs it misses
while it searches for leads at night are made up by the next ones. `robot status` shows where the plan stands. The
US: 15 a day, rising by 5 every 3 sending days to 40.

The brakes: never more than 400 from one account in any 24 hours (your ceiling; a free Gmail account is stopped for a
day at about 500, which is Gmail's hard stop, not a safe level); sending pauses by itself when Gmail answers "limit" (a day) or "blocked" (two days),
after 50 bounces in a day, and for 12 hours when at least 8 and 12% of at least 60 e-mails bounce (the **bounce
brake**; set on 15 October 2026 to stop a bad batch of addresses, not a normal day: at about 9% bounces each account
still sends its 400). After a bounce-brake pause sending starts afresh: it is judged again on the e-mails sent from then on, not
stopped again at once by the old bounces. `robot status` shows a pause (**Gmail account 1: sending PAUSED until ...**)
and the addresses that bounced lately (each one is never e-mailed again); `emails --resume` ends a pause now. Addresses
found on the business's own website go out first (they bounce least), those only an old copy of its website showed
last. The risk: Google's Gmail policy forbids unsolicited commercial mail and judges by how
recipients react (spam reports), not by a number; the more cold e-mail one personal address sends, the higher the
risk of losing the account and its inbox. Watch the bounces and replies in `robot status` in the first days.

**More Gmail accounts.** Up to three: in `settings`, fill `OUTREACH_GMAIL_ADDRESS_2` and
`OUTREACH_GMAIL_APP_PASSWORD_2` (and `_3`), each with an app password made while signed in to that account. Each
account takes its own share of the businesses, split by their e-mail domain (all addresses of one business stay with
one account), and before each new business it also reads the other accounts' memory: an address, a business or a
domain any account has e-mailed is never e-mailed by another. Each runs its own sending plan, keeps its own memory (`data/outreach-in-2.sqlite`) and its own tab (**India Outreach 2**);
they send at the same time. Replies are read in every account's inbox; alerts go to the first account (or
`OUTREACH_NOTIFY_EMAIL`). The WhatsApp Queue stays the first account's job. `check` tests every account's login;
`emails --account 2 --max 1 --copy-to you@gmail.com` sends one test e-mail from the second.

`robot status` shows what it does,
the last and next run of each job, and per city how many businesses it found and how many have an e-mail and a
phone; its first line is the switch (`Switch: ON`). `robot log` shows today's log, `robot off` stops it (the job it
is on saves first, up to 3 minutes, and runs again when the robot is back on), `robot run leads` runs a job now. A lead
search, e-mail hunt, e-mail run or update that fails (no internet at 1 AM, say) runs again by itself 10 minutes
later, up to 3 times. Before each job the robot checks the internet and waits for it (up to 10 minutes); a short drop
in the middle of a job (Wi-Fi switching, the router restarting) is waited for too, up to 10 minutes, and the job
carries on where it stopped: an e-mail Gmail could not be reached for is sent again a minute later (5 times at most),
and only a longer outage ends the job, which the robot then runs again. It starts again by itself after a restart of the tablet (Termux:Boot app) and within 15 minutes if
Android closes it (Termux:API app); both apps are already there for Plant Parlour. Keep the tablet charging and on
Wi-Fi, and Termux on **Battery: Unrestricted** and **Autostart: on** (Settings → Apps → Termux). More than one city a
day: `ROBOT_CITIES_PER_DAY=2` in `settings`; a job off: `ROBOT_EMAILS=no` (or `ROBOT_LEADS=no`). Sending can also
be paused in the code (`enabled = false` under `[outreach.email]` in `config/in/_base.toml`, or `config/us/_base.toml`
for the US, reaching the tablet with `update` or the robot's own daily update; India's is paused until you approve
its e-mail): the robot then sends nothing, follow-ups included, but still reads replies
and bounces, and `robot status` says **sending PAUSED**.

**How the e-mails are doing: `report`.** E-mails sent per day (first and follow-up), bounced, delivered, and the replies per day: interested, in the middle (a question, "how much?") and not interested. Below it, from day one, everyone who replied and has **not had an answer from you yet** (by e-mail from that Gmail account: it looks in the account's Sent folder, read-only), grouped interested / in the middle / not interested, with their e-mail address, the business, which of your Gmail accounts got it, whether you opened it, and what they wrote. Answer one and it drops off the list. `report --all` also lists the ones you answered, `report --days 30` shows a month, `report --offline` skips the Gmail look. All replies also go into `aurenflow-replies.csv` in Download (with answered / opened; opens in Google Sheets for your notes). Whether businesses opened OUR e-mails cannot be counted: the e-mails carry no tracking pixel, which would send them to spam.

**Where do the e-mails land? `emails --test-to ADDRESS ...`** sends the next first e-mail exactly as a business gets it (subject, words, PDF) from each Gmail account to your own test addresses only (no business is e-mailed, nothing is recorded): then look in each mailbox's Primary, Promotions, Updates and Spam. Use a Gmail address of yours, an Outlook/Hotmail one and the address mail-tester.com shows (it then gives a spam score).

**Moving the robot to a phone (or back).** Only one device may run it (two would e-mail the same businesses and go
over Gmail's limit), and it must take its memory along, or it starts again: the city it already searched, the
follow-ups, the sending plan, the bounces, the WhatsApp queue. On the device it runs on: `robot off`, then `move out`
(everything, also your settings, Google key and PDF, goes into `review-leads-move.zip` in Download; that device's
robot then stays off). Send the file to the other device with Quick Share (never by WhatsApp or e-mail: it holds your
Gmail app passwords). There: Termux, the one-paste setup (step 2 above), `move in`, `check`, `robot on`. Back the
same way. On mobile data: each e-mail carries the PDF (0.4 MB), so 800 e-mails are about 400 MB a day.

**By hand instead:** `leads` finds businesses (3 cities, about 4½ hours; `leads --count 1` one city), `emails` sends
this hour's share of the day's e-mails (India: **7 AM - 8 PM, mostly 9 AM - 5 PM, Monday to Saturday**; US: about
**8 PM - 3 AM India time** on US working days). A command typed
while the robot is on a job says so (`Busy: e-mail sending (the robot, since 22:09 India time)`): try again later.
`import` instead waits for that job to finish and then runs by itself. `whatsapp` goes through today's WhatsApp
messages, one tap each in WhatsApp Business (docs/WHATSAPP.md: the rules, the setup and the app's automatic replies). `update` gets the newest version of everything;
after it, `robot off` and `robot on` once start the new version of the switch too.

**Your PDF and lead lists from GitHub: `import`.** Each PDF carries an edition in its title (`IN-2026-10-15`): your
own copy is attached only when it is the same edition as the newest PDF in the code, so an outdated copy is never
sent (the newest from the code goes out instead, until you import your copy of it). Every first e-mail carries the 2-page Aurenflow PDF (named
`Aurenflow-overview.pdf` in the e-mail): India gets the India version (`marketing/pitch-in.pdf`, with the monthly review report), the US its own
one. Neither shows a price (since 15 October 2026): only the product. Since 28 November 2026 India's first e-mails and WhatsApp chats carry **one** PDF: the customer-growth brochure in Aurenflow International's design (`marketing/build_brochure.py`, words in `marketing/brochure-in.json`: reviews, follow-ups, win-backs, ad campaigns at the top since 30 November 2026, websites), with the international e-mail wording per kind of business. Save your own copy, the one with your WhatsApp number (`aurenflow-ads-india.pdf` for India, since 30 November 2026,
`Aurenflow-overview.pdf` for the US), into the tablet's Download folder, then type `import`: from then on that one
is attached. `import` also adds lead lists you downloaded from GitHub (`leads-<city>.zip`) to the Sheet:
today's rules are applied again (big chains and addresses that are not the business's are left out), businesses
already in the Sheet stay exactly as they are, and none gets a Lead ID another business already has. A GitHub list
is downloaded while signed in to GitHub, from the run's page → **Artifacts** (it stays there 7 days after the run).

**A test e-mail first.** `emails --max 1 --copy-to your@gmail.com` sends one real e-mail to the next lead and a
blind copy to you, so you see exactly what the business gets (the PDF too). About 15 minutes later,
`emails --check` reads the replies and bounces (any time of day, nothing is sent): a bounce shows up there and in
the Sheet. If the copy is not in your inbox (or Spam) after a few minutes, open the sending Gmail: the e-mail should be
in its **Sent** folder, and a "Delivery Status Notification" or "Message blocked" e-mail in its inbox means Gmail did
not deliver it.

**Next to Plant Parlour in the same Termux.** The two run side by side without touching each other:

| | Review business (this robot) | Plant Parlour |
|---|---|---|
| Commands | `getkey` `settings` `check` `leads` `emails` `update` | `pp …` (`pp status`, `pp check` …) |
| Ubuntu inside Termux | `review-leads` | `pp-ubuntu` |
| Google Cloud key, Sheet, Gmail | project `review-leads`, its Sheet, das.ravik002@gmail.com | its own |
| Runs | by itself once switched on (`robot on`), at its own times | by itself, on its timetable |

This robot never changes Termux's shared parts once they work (proot-distro, the package lists), never releases the
keep-awake lock Plant Parlour holds, and keeps its memory use for the map data under 2 GB. Its robot uses its own
start-up file (`~/.termux/boot/review-leads`), folder (`~/.review-leads`) and 15-minute check (job 7711; Plant
Parlour's is 4711), and its lead search starts at 01:00 (India) or 13:00 (US); Plant Parlour's lead run is at 06:00.

## One-time setup (Windows, about 20 minutes)

**Step 1 – Install Python.**
Open [python.org/downloads](https://www.python.org/downloads/) → click the yellow **Download Python 3.x** button
→ open the downloaded file. On the first screen tick **"Add python.exe to PATH"** (bottom) → **Install Now** →
when it says "Setup was successful" → **Close**.

**Step 2 – Download the code.**
Open [github.com/dasravik444-cpu/review-leads](https://github.com/dasravik444-cpu/review-leads) → green
**<> Code** button → **Download ZIP**. In your Downloads folder: right-click `review-leads-main.zip` →
**Properties** → if there is an **Unblock** box at the bottom, tick it → **OK**. Then right-click the ZIP →
**Extract All…** → **Extract**. Open the new folder (and the folder of the same name inside it, if there is one)
until you see `run_check`, `run_leads`, `run_emails`, `settings-example` and a `secrets` folder. This is
"your folder" from now on; you can move it to Documents.

**Step 3 – Your Google key file.**
Find the `.json` key file you downloaded from Google Cloud during setup (in Downloads, named like
`review-leads-123456-a1b2c3d4e5.json`) and drag it into the `secrets` folder. Any name is fine.
Can't find it? [console.cloud.google.com](https://console.cloud.google.com) → project `review-leads` →
search **Service accounts** → click `sheet-writer` → tab **Keys** → **Add key** → **Create new key** → **JSON** →
**Create**. Drag the new file into `secrets`. (The Sheet is shared with this account already.)

**Step 4 – Your settings.**
Double-click **`run_check`**. The first time it creates `settings.txt` and opens it in Notepad. Type after each `=`:

| Line | What to type |
|---|---|
| `RQ_SHEET_ID=` | your Sheet's ID: in the Sheet's address `…/spreadsheets/d/`**`1AbC…xyz`**`/edit`, the long bold part |
| `OUTREACH_GMAIL_ADDRESS=` | already filled in: `das.ravik002@gmail.com` |
| `OUTREACH_GMAIL_APP_PASSWORD=` | the 16-letter app password (spaces don't matter). Lost it? Make a new one at [myaccount.google.com/apppasswords](https://myaccount.google.com/apppasswords) while signed in as das.ravik002 |
| `OUTREACH_SENDER_PHONE=` | your WhatsApp number, e.g. `+91 98765 43210` |
| `OUTREACH_POSTAL_ADDRESS=` | e.g. `12 Park Street, Kolkata 700016, India` |

Save with **Ctrl+S**, close Notepad.

**Step 5 – Test.**
Double-click **`run_check`** again. The first time it installs what it needs (a few minutes of text scrolling by).
Then look for **`[OK] Google Sheet reachable`** and **`Gmail login OK`**. Press a key to close the window.
(If Windows shows "Windows protected your PC": **More info** → **Run anyway**. The file is yours.)

## Every day

- **Find leads:** double-click **`run_leads`**. It takes the next 3 US cities (cities not yet in your Sheet first:
  Washington DC, Boston, Nashville, Las Vegas, Miami…), searches each for about an hour, then hunts e-mail
  addresses for 30 minutes each, and adds the businesses with an e-mail to your Sheet. That is about 4½ hours:
  keep the computer plugged in and awake (**Settings → System → Power → Screen and sleep → When plugged in, put my
  device to sleep after: Never**). You can close the window any time: what was found so far is kept, and the
  next run continues. Your Sheet already holds many thousands of businesses, so once or twice a week is plenty.
- **Send e-mails:** double-click **`run_emails`** on US working days (Monday to Friday there), between about
  **8 PM and 3 AM India time**. Outside that it refuses, so your e-mails don't arrive at night. It sends today's
  e-mails a few minutes apart (15 a day at first, rising slowly to 40), sends the follow-ups that are due, and
  reads the replies into your Sheet. Leave the window open until it says it is done (30–90 minutes).
- **Test without sending:** in your folder, click the address bar, type `cmd`, press Enter, and type
  `python scripts\local_run.py emails --dry-run`. The e-mails it would send appear in the Sheet's
  "Email Preview" tab. `python scripts\local_run.py import` adds lead lists from your Downloads folder (see the
  Android part above).

## Let Windows do it by itself (optional)

**Start** → type **Task Scheduler** → open it → **Create Basic Task…** → Name `Send e-mails` → **Weekly** →
start time **8:45 PM**, tick Monday to Friday → **Start a program** → **Browse** → pick `run_emails.bat` in your
folder → in **Start in** type your folder's path (copy it from Explorer's address bar) → **Finish**. Then open the
task's **Properties → Settings** and tick "Run task as soon as possible after a scheduled start is missed".
Make a second task the same way for `run_leads.bat` at a time the computer is on anyway.

## Good to know

- Each city's memory is a file in the `data` folder. Don't delete it: it remembers which businesses were already
  checked. Back up the `data` folder and `settings.txt` now and then.
- To update the code later: download the ZIP again and copy `settings.txt`, the `secrets` folder and the `data`
  folder from the old folder into the new one.
- Settings live in `config/us/_base.toml` (for example `email_search = false` stops the web search).
- On a Mac: install Python from python.org, download and unzip the same way, then open Terminal, type `cd ` (with a
  space), drag your folder into the Terminal window, press Enter, and use `bash run_check.sh`,
  `bash run_leads.sh`, `bash run_emails.sh`.
- An always-on free alternative to your own computer is Oracle Cloud's "Always Free" virtual machine (it asks for
  a card to check who you are). The same commands work there.

## E-mails from AR to you (since 1 December 2026)

AR (the robot; `ar` in Termux) e-mails you at OUTREACH_NOTIFY_EMAIL in settings.txt (else its first Gmail account):

| E-mail | When |
|---|---|
| `[AR] Gmail account N (...) has stopped sending` | an account sent nothing for 3 hours (the night's lead search, the e-mail hunt and an update are not counted); again after 12 hours if still so |
| `[AR] Gmail account N (...) is sending again` | after such an e-mail, when it sends again |
| `[AR] it had stopped for a while` | AR was not running for more than 30 minutes (Android closed Termux, no power) - sent when it is back |
| `[AR] last 24 hours: N sent, N delivered, N replies, N positive` | every morning at 8 (India time), per Gmail account, with who replied positively. **No report by 9 = AR or the tablet is off**: open Termux, type `ar on` |

Switch them off with `ROBOT_ALERTS=no` / `ROBOT_DAILY_REPORT=no` in settings.txt; `ROBOT_ALERT_HOURS=2` changes the 3 hours.

