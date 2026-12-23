"""The chain filter and the agent team on Aurenflow India (owner, 23 Dec 2026, ported from WorldReach): QUALIFIER=yes
skips chains by their website, TEAM=yes adds a checked opening; anything short of a pass sends the standard e-mail."""
from __future__ import annotations

from test_outreach import SmtpWorld, Clock, cfg_with, lead, runner, sheet_with, tab, ts

from leadgen.outreach import qualify as Q
from leadgen.outreach.store import OutreachStore
from leadgen.team import agents as A
from leadgen.team import live as L

OPENING = "I noticed your website says the cafe has been run by the same family since 1987."


def found(text: str) -> dict:
    return {"pages": [("https://x.example/", text)], "location_pages": 0, "addresses": 0}


def setup(monkeypatch, *, team="yes", qualifier="yes", ok=lambda lead: True):
    monkeypatch.setenv("TEAM", team)
    monkeypatch.setenv("QUALIFIER", qualifier)
    monkeypatch.setattr(A, "research", lambda lead: {"fact": "family-run since 1987", "quote": "Family-run since 1987.",
                                                      "url": lead.website, "_pages": []})
    monkeypatch.setattr(A, "write", lambda lead, fact, intro: {"opening": OPENING, "by": "qwen3:4b", "why": ""})
    monkeypatch.setattr(A, "check", lambda lead, fact, op, body, footer, lint_fn:
                        {"ok": ok(lead), "problems": [] if ok(lead) else ["words not backed by their sentence: x"]})
    sites = {"https://chaincafe.in": found("Visit one of our 40 outlets. Own a franchise of Chain Cafe today. " * 5)}
    monkeypatch.setattr(Q, "read", lambda w: sites.get(w, found("A small cafe run by its owner in Salt Lake. " * 8)))
    monkeypatch.setattr(Q, "_ask_local", lambda s, u: {"own_locations": ["Salt Lake"], "franchise": False,
                                                       "staff_on_website": 0, "reason": "one cafe"})


LEADS = [lead(1, "Leaf Cafe", email="hello@leafcafe.in", priority="High", person="Asha Roy (Owner)"),
         lead(2, "Chain Cafe", email="owner@chaincafe.in", priority="High"),
         lead(3, "Royal Banquet", email="events@royalbanquet.in", category="Banquet")]
for i, w in enumerate(("https://leafcafe.in", "https://chaincafe.in", "https://royalbanquet.in")):
    LEADS[i]["Website"] = w


def sent_bodies(smtp):
    return {m["To"]: m.get_body(("plain",)).get_content() for m in smtp.sent}


def test_chain_skipped_and_checked_opening_sent_and_failed_check_sends_the_standard(tmp_path, monkeypatch):
    setup(monkeypatch, ok=lambda lead: lead.business != "Royal Banquet")
    sess, client = sheet_with(LEADS)
    smtp, clock = SmtpWorld(), Clock(ts(2026, 10, 14, 18))
    store = OutreachStore(str(tmp_path / "o.sqlite"))
    code, s = runner(cfg_with(), store, client, clock, smtp).run()
    got = sent_bodies(smtp)
    assert "owner@chaincafe.in" not in got and set(got) == {"hello@leafcafe.in", "events@royalbanquet.in"}
    assert OPENING in got["hello@leafcafe.in"] and OPENING not in got["events@royalbanquet.in"]
    assert "I came across Royal Banquet" in got["events@royalbanquet.in"]          # the standard opening
    assert "I came across Leaf Cafe" not in got["hello@leafcafe.in"]
    assert got["hello@leafcafe.in"].startswith("Hi Asha,")
    assert any("chain, franchise or larger firm" in n for n in s["notes"]), s["notes"]
    assert any("agent team: 1 first e-mail(s) with a checked opening, 1 with the standard" in n for n in s["notes"])
    rows = tab(sess, next(t for t in sess.tabs if "Agent Team" in t))
    by = {r["Business"] or r["Key"]: r for r in rows}
    assert by["Leaf Cafe"]["E-mail Used"] == "team" and by["Leaf Cafe"]["Opening Sent"] == OPENING
    assert by["Leaf Cafe"]["Status"].startswith("sent") and by["Leaf Cafe"]["Fit"] == "keep"
    assert by["Royal Banquet"]["E-mail Used"] == "standard" and by["Royal Banquet"]["Why Standard"].startswith("checker")
    assert by["Chain Cafe"]["Fit"] == "skip" and by["Chain Cafe"]["E-mail Used"] == "no e-mail"


def test_off_changes_nothing(tmp_path, monkeypatch):
    setup(monkeypatch, team="", qualifier="")
    sess, client = sheet_with(LEADS)
    smtp, clock = SmtpWorld(), Clock(ts(2026, 10, 14, 18))
    runner(cfg_with(), OutreachStore(str(tmp_path / "o.sqlite")), client, clock, smtp).run()
    got = sent_bodies(smtp)
    assert len(got) == 3 and all(OPENING not in b for b in got.values())
    assert all(not tab(sess, t) for t in sess.tabs if "Agent Team" in t)


def test_the_sentence_behind_the_offer_stays_after_the_team_sentence(tmp_path, monkeypatch):
    """The robot's short first e-mail opens with {seen_intro}; when that says what we saw on their website (the
    reason for the offer), the team's sentence goes in front of it and it stays."""
    setup(monkeypatch)
    from leadgen.outreach import templates as T
    monkeypatch.setattr(T, "offer_for", lambda lead, oc=None: "receptionist")
    seen = "I couldn't find online booking on the Leaf Cafe website, so I guess people mostly call or WhatsApp."
    body = f"Hi Asha,\n\n{seen} We set up an assistant.\n\nShall I send the 3-page overview?\n\nRavik\nfooter"
    ctx = {"seen_intro": seen, "intro": "I came across Leaf Cafe.", "footer": "footer"}
    team = L.LiveTeam(OutreachStore(str(tmp_path / "o.sqlite")), cfg_with()["outreach"])
    from types import SimpleNamespace
    ld = SimpleNamespace(key="k1", business="Leaf Cafe", category_label="Cafe", website="https://leafcafe.in",
                         lead_id="RQ-1")
    assert team.first_body(ld, ctx, "subject", body) == body.replace(seen, OPENING + " " + seen)
