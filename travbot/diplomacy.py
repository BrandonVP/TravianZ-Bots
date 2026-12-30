"""Alliance building between the bots, through the normal Embassy and alliance pages.

Configured per bot in state/diplomacy.json (kept apart from plan.json, which the AI advisor rewrites):

    {"role": "founder", "tag": "ACCORD", "name": "The Accord",
     "invite": ["AIRoman", "AITeuton"]}                     # AIBot
    {"role": "member", "accept_from": ["The Accord", "ACCORD"],
     "founder": "AIBot"}                                     # the other bots
    {"role": "founder", "tag": "ACCORD", "name": "The Accord", "invite": [...],
     "half": "north", "recruit_per_day": 5}                  # a half's founder also recruits human players

founder: with an Embassy at level 3 it founds the alliance, then invites each player on its list (again after a
         day if they still have not joined), sending each a personal message.
         With "half": "north" or "south" it also recruits human players who start in that half of the map
         (plan 2026-10-29-ai-allies-for-players): active, in no alliance, a few hours after they registered; at most
         "recruit_per_day" invitations a day, each player at most twice, "reinvite_days" apart, never past the
         alliance's member limit. New human members get a welcome letter. Letters are templates; real questions
         are answered by hand (mail/mailbot.py) - the bot never reads or marks its inbox.
member:  with an Embassy at level 1 it accepts an invitation from an alliance on its accept_from list and thanks
         the founder. Until then it waits - embassy_target() puts the Embassy first in the capital's building targets
         (also after its only Embassy is destroyed and the game drops it from the alliance).

Runtime progress lives in state/diplomacy_state.json. The game decides everything; the bot only uses its pages.
"""
import json
import logging
import math
import time

from . import parse, rules

log = logging.getLogger(__name__)

REINVITE_S = 24 * 3600
FOUND_RETRY_S = 3600   # a founding the game refused (the alliance still exists) is tried again this much later
FOUNDER_CHECK_S = 3600  # how often a member looks whether its founder is still in the alliance
SPARE_MAIN_LEVEL = 5   # a village takes the spare Embassy once its Main Building has this level
NEVER_PLAYED_S = 600   # last page view within 10 min of sign-up: never really played (2026-11-24)
RECRUIT_DEFAULTS = {"recruit_after_h": 3, "recruit_per_day": 5, "reinvite_days": 7, "max_invites": 2}


def _load(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _save(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    tmp.replace(path)


class Diplomacy:
    def __init__(self, state_dir, me, writer=None):
        self.config_path = state_dir / "diplomacy.json"
        self.state_path = state_dir / "diplomacy_state.json"
        self.me = me
        # writer(kind, context) -> (subject, text): letters, AI-written when the advisor PC is up
        self.writer = writer or template_letter

    def config(self):
        return _load(self.config_path, {"role": "none"})

    def summary(self):
        st = _load(self.state_path, {})
        return {"role": self.config().get("role", "none"), "alliance": st.get("alliance"),
                "invited": sorted(st.get("invited", {})), "members": st.get("members", [])}

    def embassy_target(self):
        """{"name": "Embassy", "level": n} while this bot should be in an alliance and is not (e.g. its only
        Embassy was destroyed), else None. The capital builds it first: level 1 to accept an invitation,
        3 for a founder to found the alliance again."""
        role = self.config().get("role", "none")
        if role not in ("founder", "member"):
            return None
        if _load(self.state_path, {}).get("alliance"):
            return None
        return {"name": "Embassy", "level": 3 if role == "founder" else 1}

    def spare_embassy_target(self, vid, state, known_ids):
        """{"name": "Embassy", "level": n} for the one village, not the capital, that keeps a second Embassy
        (Brandon 2026-12-29: AIBot's only Embassy was destroyed, the game dropped it from its own alliance and
        made another bot the leader). The first village without an Embassy and with Main Building
        SPARE_MAIN_LEVEL takes the job and keeps it (diplomacy_state.json "spare") until the bot loses it."""
        role = self.config().get("role", "none")
        if role not in ("founder", "member") or vid is None:
            return None
        st = _load(self.state_path, {})
        spare = st.get("spare")
        if spare is not None and known_ids and spare not in known_ids:
            spare = None   # that village is gone
        if spare is None:
            if rules.find_slot(state, "Embassy") or rules.building_level(state, "Main Building") < SPARE_MAIN_LEVEL:
                return None
            st = _load(self.state_path, {"alliance": None, "invited": {}, "members": [], "letters": []})
            st["spare"] = spare = vid
            _save(self.state_path, st)
        if spare != vid:
            return None
        return {"name": "Embassy", "level": 3 if role == "founder" else 1}

    def step(self, client, villages, dry_run=False):
        """One diplomacy step per round. `villages`: [{"id", "name", "state"}]. Returns a log line or None."""
        cfg = self.config()
        role = cfg.get("role", "none")
        if role not in ("founder", "member"):
            return None
        # the Embassy with the highest level among the bot's villages
        best = None
        for v in villages:
            slot = rules.find_slot(v["state"], "Embassy")
            if slot:
                lvl = rules.building_level(v["state"], "Embassy")
                if best is None or lvl > best[2]:
                    best = (v, slot, lvl)
        if best is None:
            # Local change 2026-12-23: no Embassy left (destroyed in an attack): the game has dropped the player
            # from the alliance. Record that, so embassy_target() has the capital rebuild one and the waiting
            # invitation can be accepted again.
            st = _load(self.state_path, {"alliance": None, "invited": {}, "members": [], "letters": []})
            if st.get("alliance"):
                st["alliance"] = None
                _save(self.state_path, st)
                return "no Embassy left: out of the alliance, rebuilding one"
            return None
        v, slot, level = best
        st = _load(self.state_path, {"alliance": None, "invited": {}, "members": [], "letters": []})
        client.select_village(v["id"]) if v.get("id") is not None else None
        page = parse.parse_embassy(client.get(f"build.php?id={slot}"))
        st["alliance"] = page["alliance"]
        if role == "founder":
            msg = self._founder(client, cfg, st, page, slot, level, dry_run)
        else:
            msg = self._member(client, cfg, st, page, slot, dry_run)
        _save(self.state_path, st)
        return msg

    # --- founder ---------------------------------------------------------------

    def _founder(self, client, cfg, st, page, slot, level, dry_run):
        if not page["alliance"]:
            # 2026-12-29: a founder that lost its Embassy is dropped while the alliance lives on under a new
            # leader. Its own alliance cannot be founded twice: it goes back in by invitation, like a member.
            own = {cfg["name"].lower(), cfg["tag"].lower()}
            for inv in page["invites"]:
                if inv["alliance"].lower() not in own:
                    continue
                if dry_run:
                    return f"[dry-run] would accept the invitation back into {inv['alliance']}"
                client.get(inv["accept_href"])
                page = parse.parse_embassy(client.get(f"build.php?id={slot}"))
                st["alliance"] = page["alliance"]
                if not page["alliance"]:
                    return f"could not accept the invitation back into {inv['alliance']} yet"
                return f"back in {inv['alliance']} by invitation"
            if level < 3:
                return None  # the plan builds the Embassy up to 3 first
            if time.time() - st.get("found_failed", 0) < FOUND_RETRY_S:
                return None
            if dry_run:
                return f"[dry-run] would found the alliance [{cfg['tag']}] {cfg['name']}"
            client.post("build.php", {"ft": "ali1", "id": slot, "ally1": cfg["tag"], "ally2": cfg["name"], "s1": "ok"})
            page = parse.parse_embassy(client.get(f"build.php?id={slot}"))
            st["alliance"] = page["alliance"]
            if not page["alliance"]:
                st["found_failed"] = time.time()
                return "could not found the alliance (it exists already?): waiting for an invitation back into it"
            st.pop("found_failed", None)
            return f"founded the alliance [{cfg['tag']}] {cfg['name']}"

        members = parse.parse_alliance_members(client.get("allianz.php"))
        st["members"] = members
        now = time.time()
        if 4 not in parse.parse_alliance_rights(client.get("allianz.php?s=5")):
            return None   # back in as a plain member: the leader gives the rights back (_founder_care)
        for name in cfg.get("invite", []):
            if name in members:
                continue
            last = st["invited"].get(name, 0)
            if now - last < REINVITE_S:
                continue
            if dry_run:
                return f"[dry-run] would invite {name} to {cfg['name']}"
            html = client.post("allianz.php", {"s": 5, "o": 4, "a": 4, "a_name": name, "s1": "ok"})
            err = parse.parse_form_error(html)
            st["invited"][name] = now
            if err and "already in this alliance" in err.lower():
                st["members"] = st["members"] + [name]   # the member list missed them: nothing to do
                continue
            if err and "permission" in err.lower():
                return None   # back in as a plain member: the leader gives the rights back (_founder_care)
            if err and "already invited" not in err.lower():
                return f"invitation to {name} refused: {err}"
            subject, text = self.writer("invite", {"me": self.me, "to": name, "alliance": cfg["name"],
                                                   "tag": cfg["tag"], "members": members})
            client.send_message(name, subject, text)
            st["letters"] = (st.get("letters", []) + [{"to": name, "subject": subject, "time": int(now)}])[-20:]
            return f"invited {name} to [{cfg['tag']}] {cfg['name']} and wrote: {subject}"
        if cfg.get("half") in ("north", "south"):
            return self._humans(client, cfg, st, dry_run)
        return None

    # --- human players (founder of a half's alliance) -------------------------

    def _humans(self, client, cfg, st, dry_run):
        """Welcome new human members, then invite at most one human player per round."""
        ally = json.loads(client.get("ajax.php?f=tzbot&a=ally"))
        if not ally.get("alliance"):
            return None
        now = time.time()
        humans = [m for m in ally["members"] if not m["bot"]]
        bot_villages = [(v, m["name"]) for m in ally["members"] if m["bot"] for v in m["villages"]]
        welcomed = st.setdefault("welcomed", None)
        if welcomed is None:
            # first run: the humans already in the alliance get no welcome letter
            st["welcomed"] = [m["uid"] for m in humans]
            welcomed = st["welcomed"]
        for m in humans:
            if m["uid"] in welcomed:
                continue
            cap = next((v for v in m["villages"] if v["capital"]), (m["villages"] or [None])[0])
            near = _nearest(cap, bot_villages) if cap else None
            ctx = {"me": self.me, "to": m["name"], "alliance": cfg["name"], "tag": cfg["tag"],
                   "village": cap["name"] if cap else "", "near": near}
            if dry_run:
                return f"[dry-run] would welcome {m['name']} to {cfg['name']}"
            subject, text = template_letter("welcome", ctx)
            client.send_message(m["name"], subject, text)
            welcomed.append(m["uid"])
            st["letters"] = (st.get("letters", []) + [{"to": m["name"], "subject": subject, "time": int(now)}])[-20:]
            return f"welcomed {m['name']} to [{cfg['tag']}] {cfg['name']}"

        opt = dict(RECRUIT_DEFAULTS, **{k: cfg[k] for k in RECRUIT_DEFAULTS if k in cfg})
        if ally["alliance"]["max"] and len(ally["members"]) >= ally["alliance"]["max"]:
            return None  # the Embassy is full; it grows with the plan
        rec = st.setdefault("recruits", {})
        today = [t for r in rec.values() for t in r.get("times", []) if now - t < 86400]
        if len(today) >= opt["recruit_per_day"]:
            return None
        member_ids = {m["uid"] for m in ally["members"]}
        for p in json.loads(client.get("ajax.php?f=tzbot&a=recruits")).get("players", []):
            if p["half"] != cfg["half"] or p["uid"] in member_ids:
                continue
            if now - p["registered"] < opt["recruit_after_h"] * 3600:
                continue
            if p.get("last_active", 0) - p["registered"] < NEVER_PLAYED_S:
                continue   # never played past sign-up (e.g. accounts an admin created): an invitation is wasted
            r = rec.get(str(p["uid"]), {"times": []})
            if len(r["times"]) >= opt["max_invites"] or (r["times"] and now - r["times"][-1] < opt["reinvite_days"] * 86400):
                continue
            near = _nearest(p["capital"], bot_villages)
            if dry_run:
                return f"[dry-run] would invite {p['name']} ({p['capital']['x']}|{p['capital']['y']}) to {cfg['name']}"
            html = client.post("allianz.php", {"s": 5, "o": 4, "a": 4, "a_name": p["name"], "s1": "ok"})
            err = parse.parse_form_error(html)
            r["times"].append(now)
            rec[str(p["uid"])] = r
            if err and "already invited" not in err.lower():
                return f"invitation to {p['name']} refused: {err}"
            ctx = {"me": self.me, "to": p["name"], "alliance": cfg["name"], "tag": cfg["tag"],
                   "village": p["capital"]["name"], "near": near, "again": len(r["times"]) > 1}
            subject, text = template_letter("invite_player", ctx)
            client.send_message(p["name"], subject, text)
            st["letters"] = (st.get("letters", []) + [{"to": p["name"], "subject": subject, "time": int(now)}])[-20:]
            return f"invited {p['name']} to [{cfg['tag']}] {cfg['name']} and wrote: {subject}"
        return None

    # --- member ----------------------------------------------------------------

    def _founder_care(self, client, cfg, st, dry_run):
        """A member looks after a founder that fell out of the alliance (2026-12-29). Hourly: if the founder
        is missing, invite it; once it is back, give it every right again. Both work only for the member the
        game made leader - the others are refused and stay quiet."""
        founder = cfg.get("founder")
        now = time.time()
        if not founder or now - st.get("founder_check", 0) < FOUNDER_CHECK_S:
            return None
        st["founder_check"] = now
        ids = parse.parse_alliance_member_ids(client.get("allianz.php"))
        if not ids:
            return None   # the member list could not be read: do nothing
        rights = parse.parse_alliance_rights(client.get("allianz.php?s=5"))
        if 4 not in rights or 1 not in rights:
            st.pop("restore", None)   # not the leader: the game would refuse both steps without saying so
            st.pop("restore_tries", None)
            return None
        if founder not in ids:
            if now - st.get("invited", {}).get(founder, 0) < REINVITE_S:
                return None
            if dry_run:
                return f"[dry-run] would invite the founder {founder} back"
            st.setdefault("invited", {})[founder] = now
            err = parse.parse_form_error(client.post("allianz.php", {"s": 5, "o": 4, "a": 4, "a_name": founder,
                                                                     "s1": "ok"}))
            if err and "already invited" not in err.lower():
                return None if "permission" in err.lower() else f"invitation to the founder {founder} refused: {err}"
            st["restore"] = founder
            return f"invited the founder {founder} back into the alliance"
        if st.get("restore") == founder:
            if dry_run:
                return f"[dry-run] would give the founder {founder} its rights back"
            data = {"s": 5, "o": 1, "a": 1, "a_user": ids[founder], "a_titel": "Founder", "s1": "ok"}
            data.update({f"e{i}": 1 for i in range(1, 8)})
            err = parse.parse_form_error(client.post("allianz.php", data))
            if err:
                st["restore_tries"] = st.get("restore_tries", 0) + 1
                if st["restore_tries"] >= 3:   # give up after three hourly tries
                    st.pop("restore", None)
                    st.pop("restore_tries", None)
                return f"could not give the founder {founder} its rights back: {err}"
            st.pop("restore", None)
            st.pop("restore_tries", None)
            return f"gave the founder {founder} its rights back"
        return None

    def _member(self, client, cfg, st, page, slot, dry_run):
        if page["alliance"]:
            return self._founder_care(client, cfg, st, dry_run)
        wanted = {n.lower() for n in cfg.get("accept_from", [])}
        for inv in page["invites"]:
            if inv["alliance"].lower() not in wanted:
                continue
            if dry_run:
                return f"[dry-run] would accept the invitation from {inv['alliance']}"
            client.get(inv["accept_href"])
            page = parse.parse_embassy(client.get(f"build.php?id={slot}"))
            st["alliance"] = page["alliance"]
            if not page["alliance"]:
                return f"could not accept the invitation from {inv['alliance']} yet"
            founder = cfg.get("founder")
            if founder:
                subject, text = self.writer("accept", {"me": self.me, "to": founder, "alliance": inv["alliance"]})
                client.send_message(founder, subject, text)
            return f"joined {inv['alliance']}"
        return None


def join_list(parts):
    """["600 wood", "600 clay", "128 crop"] -> "600 wood, 600 clay and 128 crop"."""
    parts = [p for p in parts if p]
    if len(parts) <= 1:
        return "".join(parts)
    return ", ".join(parts[:-1]) + " and " + parts[-1]


def _your(village):
    """"your Nova Roma", but "Livia's village" (a name that already says whose it is)."""
    return village if "'s " in f"{village} ".lower() else f"your {village}"


def own_name(village, owner):
    """A village named in a letter to its owner: "Nova Roma", but "your village" for the game's default name
    ("Livia's village": nobody is written to about "Livia's village" when they are Livia)."""
    return "your village" if village.strip().lower() in (f"{owner}'s village".lower(), f"{owner}s village".lower()) else village


def template_letter(kind, ctx):
    """Plain letters for when the AI writer is unavailable."""
    if kind == "invite":
        return (f"An alliance of neighbours",
                f"Greetings {ctx['to']},\n\nOur villages grow side by side, and the land around us is wide. "
                f"I have founded {ctx['alliance']} [{ctx['tag']}] so that neighbours can stand together: "
                f"we share surplus, warn each other of raiders and grow stronger as one.\n\n"
                f"An invitation is waiting for you at your Embassy. You would be most welcome.\n\n{ctx['me']}")
    if kind == "accept":
        return (f"Re: An alliance of neighbours",
                f"Greetings {ctx['to']},\n\nI have accepted your invitation and joined {ctx['alliance']}. "
                f"My village is ready to stand with yours - may our merchants travel safely between us.\n\n{ctx['me']}")
    if kind == "invite_player":
        near = ctx.get("near")
        if ctx.get("again"):
            # the second and last invitation (max_invites), a week after the first
            near_line = (f"{near['place']} is {near['away']} from you, and we look after our own. "
                         if near else "we look after our own. ")
            return (f"Still an open door: {ctx['alliance']}",
                    f"Greetings {ctx['to']},\n\nA week ago I wrote to you about {ctx['alliance']} [{ctx['tag']}]. "
                    f"The offer stands: {near_line}The invitation is still at your Embassy.\n\n"
                    f"This is the last time I will ask - the door stays open.\n\n{ctx['me']}")
        where = (f"{near['place']} lies {near['away']} from {_your(ctx['village'])}"
                 if near else f"our villages are not far from {_your(ctx['village'])}")
        return (f"Neighbours in arms: {ctx['alliance']}",
                f"Greetings {ctx['to']},\n\nNews of a new settlement travels fast - {where}. "
                f"We of {ctx['alliance']} [{ctx['tag']}] look after our own: we send grain and timber to young villages, "
                f"and when raiders come we march to help, however few we can spare.\n\n"
                f"An invitation waits for you at your Embassy (you can build one once your Town Center reaches level 1). "
                f"Join us if you wish - and if you ever want to leave for another alliance, you part as a friend.\n\n{ctx['me']}")
    if kind == "welcome":
        near = ctx.get("near")
        help_line = (f"Your nearest friend is {near['place']}, {near['away']} away."
                     if near else "Our villages are spread across this half of the world.")
        return (f"Welcome to {ctx['alliance']}",
                f"Greetings {ctx['to']},\n\nWelcome to {ctx['alliance']} [{ctx['tag']}]! {help_line}\n\n"
                f"While your village is young we will send it resources now and then, and if you are attacked, "
                f"we will send what troops we can. Write to any of us whenever you need something - "
                f"we are not always at our desks, but we answer.\n\n{ctx['me']}")
    if kind == "gift":
        # the first gift and then at most one note a week (humans.gifts); "most": what the shipment is mostly made of
        most = f" Mostly {ctx['most']} this time." if ctx.get("most") else ""
        ctx = dict(ctx, village=own_name(ctx["village"], ctx["to"]))
        if ctx.get("again"):
            return (f"More supplies for {ctx['village']}",
                    f"Greetings {ctx['to']},\n\nMy merchants are on the road to {ctx['village']} again, with "
                    f"{ctx['what']}.{most} If something else is short, write and say what - I would rather send "
                    f"what you need than guess.\n\n{ctx['me']}")
        return (f"Supplies for {ctx['village']}",
                f"Greetings {ctx['to']},\n\nOur merchants are on the road to {ctx['village']} with {ctx['what']}.{most} "
                f"A growing village needs a hand - use it well, and grow strong.\n\n{ctx['me']}")
    if kind == "checkin":
        # once, to a member the bots look after (travbot/care.py): how they are doing and exactly what they can
        # ask for - each line is something letters.py / asks.py really do
        ctx = dict(ctx, village=own_name(ctx["village"], ctx["to"]))
        where = f"{ctx['village']} ({ctx['x']}|{ctx['y']})"
        where = where[0].upper() + where[1:]
        near = (f"My nearest village is about {ctx['squares']} squares from yours, and I see how it grows. "
                if ctx.get("squares") else "I have watched your village grow. ")
        text = (f"Greetings {ctx['to']},\n\n" + ("I should have written sooner. " if ctx.get("late") else "")
                + f"{near}{where} stands at {ctx['pop']:,} "
                f"people now, and you have built it steadily. How are you getting on? Is anything holding you back?\n\n")
        if ctx.get("requests", True):
            text += ("You are one of us, so use us. Write to me in plain words and you will get a straight answer:\n\n"
                     "Resources - say what you are short of, and once a day I will load the merchants for you.\n"
                     "Defenders - if an attack is coming, send me the coordinates of your village and the time it "
                     "lands, and I will send what troops I can spare.\n"
                     "Scouts - name a village of someone who has attacked our alliance, or an Etruscan village, with "
                     "its coordinates, and I will have a look and tell you what stands there.\n"
                     "An attack together - name such a village and the hour you want to strike. I look at it first "
                     "and tell you honestly yes or no; if it is yes, you get the second my troops land, so that "
                     "yours can land with them.\n\n")
        text += (("Either way my merchants will keep coming your way while your village grows, and "
                  if ctx.get("gifts", True) else "Either way ")
                 + f"I will send word now and then of what the alliance is doing.\n\n{ctx['me']}")
        return (f"How are things at {ctx['village']}?"[:50], text)
    if kind == "starter":
        # the first of the daily shipments to a new player under beginner's protection (humans.starter_gifts)
        return (f"Supplies for {ctx['village']}",
                f"Greetings {ctx['to']},\n\nA new settlement needs a hand. Our merchants are on the road to "
                f"{ctx['village']} with {ctx['what']}. While your beginner's protection lasts, more will follow "
                f"now and then - use it well, and grow strong."
                + ("" if ctx.get("member") else " You owe us nothing for it.") + f"\n\n{ctx['me']}")
    if kind == "reinforce" and len(ctx.get("parts") or {}) > 1:
        # one letter for the whole alliance's help against one attack (humans.send_help_letters, 2026-12-18:
        # Kat of the Dead got 13 letters in 12 hours, one from every bot that sent troops)
        me, parts = ctx["me"], ctx["parts"]
        order = [me] + sorted(b for b in parts if b != me) if me in parts else sorted(parts)
        said = "; ".join(f"I have sent {parts[b]['what']}" if b == me else f"{b} sends {parts[b]['what']}"
                         for b in order)
        total = sum(p.get("troops", 0) for p in parts.values())
        return (f"Help is on the way to {ctx['village']}",
                f"Greetings {ctx['to']},\n\nOur scouts saw an enemy marching on {ctx['village']}, and the alliance "
                f"is coming to stand with you: {said}" + (f" - {total:,} troops in all" if total else "")
                + ". Hold the walls, you will not face them alone.\n\n" + me)
    if kind == "reinforce":
        if ctx.get("parts"):   # this bot's troops alone
            p = next(iter(ctx["parts"].values()))
            ctx = dict(ctx, what=p["what"], small=p.get("troops", 0) < ctx.get("small_force", 100))
        return (f"Help is on the way to {ctx['village']}",
                f"Greetings {ctx['to']},\n\nOur scouts saw an enemy marching on {ctx['village']}. "
                f"I have sent {ctx['what']} to stand with you - "
                + ("not many, but you will not face them alone." if ctx.get("small", True)
                   else "hold the walls, you will not face them alone.")
                + f"\n\n{ctx['me']}")
    if kind == "wonder":
        # a member has started a Wonder: congratulations and exactly the help this bot gives (travbot/wonder.py)
        where = f"{ctx['village']} ({ctx['x']}|{ctx['y']})"
        help_parts = []
        if ctx.get("markets"):
            help_parts.append("my merchants will carry everything my villages can spare to it"
                              if ctx["markets"] > 1 else "my merchants will carry what my village can spare to it")
        if ctx.get("troop_villages"):
            help_parts.append("my defenders will march to its walls and stay there - "
                              "twice as many once the Etruscans start attacking it")
        if help_parts:
            help_line = "From today " + join_list(help_parts) + "."
        else:
            n = ctx.get("nearest")
            help_line = ("My villages are still too far away and too young to send much"
                         + (f" (the nearest is {n['away']} from you)" if n else "")
                         + ", but write to me if you need something and I will do what I can.")
        ally = f"All of {ctx['alliance']}" if ctx.get("alliance") else "We"
        # only a bot whose defenders can reach the Wonder promises to stand in the way
        stand = ("will stand with you until the last level is laid; whoever comes for it will have to go through us first."
                 if ctx.get("troop_villages") else "will stand with you until the last level is laid.")
        return (f"A Wonder at {ctx['village']}"[:50],
                f"Greetings {ctx['to']},\n\nWord has reached me that the first stones of a Wonder of the Ancients "
                f"are rising at {where}. Few rulers ever dare it - you have my admiration.\n\n{help_line} "
                f"{ally} {stand}\n\n{ctx['me']}")
    return ("Greetings", f"Greetings {ctx.get('to', '')},\n\n{ctx['me']}")


def _nearest(village, bot_villages):
    """The bot village nearest to `village` ({x, y}): {"bot", "village", "dist", "days"} or None."""
    best = None
    for v, owner in bot_villages:
        d = math.hypot(v["x"] - village["x"], v["y"] - village["y"])
        if best is None or d < best["dist"]:
            best = {"bot": owner, "village": v["name"], "x": v["x"], "y": v["y"], "dist": d}
    if best:
        # "AITeuton at Alesia (12|-4)"; a default name ("AITeuton's village") is not repeated
        name = best["village"]
        default = name.lower() in (f"{best['bot']}'s village".lower(), f"{best['bot']}s village".lower())
        best["place"] = f"{best['bot']} at ({best['x']}|{best['y']})" if default else f"{best['bot']} at {name} ({best['x']}|{best['y']})"
        n = max(1, round(best["dist"]))
        best["away"] = "one square" if n == 1 else f"about {n} squares"
    return best
