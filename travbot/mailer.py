"""Bot mail with the local AI model: the bots answer players' letters and thank them for resources.

This takes over what was done by hand with mail/mailbot.py (same record file, mail/replied.json, so nothing
is answered twice). It runs inside each bot's own loop and uses that bot's logged-in GameClient, at most every
MAIL_EVERY_S. Like a person, a bot answers some minutes after a letter or a delivery arrives (REPLY_MIN_S..
REPLY_MAX_S), and only while it is "awake" (AWAKE_FROM..AWAKE_TO, server time).

The model only writes text; it cannot make the bot do anything. The facts it is given about what the bots
really do (gifts, defence) keep it from promising more. When the model is unreachable, nothing is sent and the
letter waits for the next round.

Enabled with TRAVBOT_MAIL_AI=1 (and TRAVBOT_OLLAMA_URL / TRAVBOT_ADVISOR_MODELS for the model).

2026-12-18, after reading what the bots wrote to Tut54 and Caesar2k1:
- a letter that only says thanks (or ok, got it) gets no answer (bare_ack). Tut54 wrote "thanks" twice and got
  the same paragraph back twice, 30 minutes apart; a person lets a thank-you be.
- the model is told where the writer's villages are and how far the bot's nearest village is (_where). It wrote
  "My villages stand close to yours" to a player 30 squares away.
- a reply too much like one the bot already sent that player is written again once, and dropped if it still is
  (_unrepeated, REPEAT_SIMILAR).
"""
import difflib
import json
import logging
import math
import pathlib
import random
import re
import threading
import time

import requests
from bs4 import BeautifulSoup

from . import llm

log = logging.getLogger(__name__)

MAIL_EVERY_S = 10 * 60
REPLY_MIN_S = 5 * 60
REPLY_MAX_S = 40 * 60
AWAKE_FROM, AWAKE_TO = 7, 23          # server hours when the bots write
MAX_PER_ROUND = 3                     # letters written per bot per round
SYSTEM_SENDERS = {"", "multihunter", "support", "taskmaster", "nature", "natars", "system", "sentry"}
TRIBES = {1: "Romans", 2: "Teutons", 3: "Gauls", 6: "Egyptians", 7: "Huns", 8: "Spartans", 9: "Vikings"}
RES = ["wood", "clay", "iron", "crop"]
REPLY_SCHEMA = {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}
ACK_WORDS = frozenset("""thanks thank thankyou thx ty tyvm tnx thanx you u very much so a lot lots again ok okay k kk
    cool great nice perfect awesome got it appreciate appreciated cheers for the your this that support help gift gifts
    resources supplies man mate friend bro all""".split())
ACK_CORE = frozenset("""thanks thank thankyou thx ty tyvm tnx thanx ok okay k kk cool great nice perfect awesome
    got appreciate appreciated cheers""".split())   # ... and one of these must be there ("help" alone is a request)
ACK_MAX_CHARS = 60          # a longer letter says something, even when every word is polite
NEAR_SQUARES = 10           # the model may call a village near only under this many squares
REPEAT_SIMILAR = 0.8        # a reply this much like an earlier one to the same player is a repeat
REPEAT_KEEP = 5             # replies remembered per player
TRIES_PER_MODEL = 2         # a reply in the wrong shape is asked for once more

_lock = threading.Lock()   # replied.json is shared by all bot threads


def own_words(body):
    """The writer's own words: the game puts the letter they answer below a line of underscores."""
    return re.split(r"_{5,}", body or "", maxsplit=1)[0].strip()


def bare_ack(body):
    """True when a letter says nothing but thanks, ok or got it: it needs no answer."""
    own = own_words(body)
    if not own or len(own) > ACK_MAX_CHARS:
        return False
    words = re.findall(r"[a-z]+", own.lower())
    if not words:
        return len(own) <= 10   # an emoji or a "!" alone
    return all(w in ACK_WORDS for w in words) and any(w in ACK_CORE for w in words)


def similar(a, b):
    norm = lambda t: " ".join(re.findall(r"[a-z0-9]+", (t or "").lower()))
    return difflib.SequenceMatcher(None, norm(a), norm(b)).ratio()


class Mailer:
    def __init__(self, client, me, tribe, state_dir, ollama_url, models, all_bots):
        self.c = client
        self.me = me
        self.tribe = tribe
        self.state_dir = pathlib.Path(state_dir)
        self.ollama = ollama_url.rstrip("/")
        self.models = models
        self.bots = set(all_bots)
        self.record = self.state_dir.parent / "mail" / "replied.json"
        self.last = 0.0
        self.requests = None   # travbot.letters.Requests: letters from members become actions (set by main)
        self.ally_feed = None  # () -> the game's alliance feed (HumanAllies.ally), for where members live (set by main)

    # --- record (same format as mail/mailbot.py, plus "seen" first-sighting times) --------------

    def _load(self):
        try:
            return json.loads(self.record.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _update(self, fn):
        with _lock:
            st = self._load()
            fn(st)
            self.record.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.record.with_suffix(".tmp")
            tmp.write_text(json.dumps(st, indent=2), encoding="utf-8")
            tmp.replace(self.record)

    # --- game pages ------------------------------------------------------------------------------

    def _inbox(self):
        out = []
        soup = BeautifulSoup(self.c.get("nachrichten.php"), "html.parser")
        for tr in soup.select("table#overview tbody tr"):
            a, s = tr.select_one("td.top a"), tr.select_one("td.send")
            if not a or not s or not s.find("a"):
                continue
            out.append({"id": int(re.search(r"id=(\d+)", a["href"]).group(1)), "subject": a.get_text(strip=True),
                        "sender": s.get_text(strip=True), "new": "(new)" in tr.get_text()})
        return out

    def _read(self, mid):
        soup = BeautifulSoup(self.c.get(f"nachrichten.php?id={mid}"), "html.parser")
        msg = soup.select_one("#message") or soup.select_one("div.message")
        return msg.get_text("\n", strip=True)[:2000] if msg else ""

    def _deliveries(self, pages=2):
        out = []
        for p in range(pages):
            soup = BeautifulSoup(self.c.get(f"berichte.php?t=2&s={p * 20}&o=0"), "html.parser")
            rows = soup.select("table#overview tbody tr")
            for tr in rows:
                a = tr.select_one("td.sub a")
                if a and "send resources to" in a.get_text():
                    out.append((int(re.search(r"id=(\d+)", a["href"]).group(1)), a.get_text(strip=True)))
            if len(rows) < 20:
                break
        return out

    def _trade(self, rid):
        soup = BeautifulSoup(self.c.get(f"berichte.php?id={rid}"), "html.parser")
        t = soup.select_one("table#trade")
        if not t:
            return None
        pl = t.select_one('thead a[href*="spieler.php?uid="]')
        txt = t.get_text(" ")
        nums = [int(n) for n in re.findall(r"\d+", txt[txt.find("Resources"):])][:4]
        return {"sender": pl.get_text(strip=True) if pl else "", "amounts": dict(zip(RES, nums))}

    # --- the model -------------------------------------------------------------------------------

    def _alliance(self):
        try:
            d = json.loads((self.state_dir / "diplomacy.json").read_text(encoding="utf-8"))
            return f'"{d.get("name")}" [{d.get("tag")}]' if d.get("name") else None
        except (OSError, ValueError):
            return None

    def _facts(self):
        """What the bot really has, from the status.json its own loop writes every round."""
        try:
            st = json.loads((self.state_dir / "status.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return ""
        lines, needs = [], []
        for v in st.get("villages") or []:
            res = v.get("resources") or {}
            x, y = (v.get("coords") or [None, None])[:2]
            parts, fills = [], {}
            for k in ("wood", "clay", "iron", "crop"):
                r = res.get(k) or {}
                amt, cap, prod = int(r.get("amount", 0)), int(r.get("cap", 0) or 1), int(r.get("prod", 0))
                fills[k] = amt / cap
                parts.append(f"{k} {amt:,}/{cap:,} ({prod:+,}/h)")
            size = sum(int(f.get("level", 0)) for f in (v.get("fields") or []))
            build = (v.get("queue") or [{}])[0].get("name")
            lines.append(f"- {v.get('name')} ({x}|{y}), fields total level {size}: " + ", ".join(parts)
                         + (f"; building {build}" if build else ""))
            low = min(fills, key=fills.get) if fills else None
            needs.append((size, sum(fills.values()) / max(1, len(fills)), v.get("name"), x, y, low))  # youngest first
        if not lines:
            return ""
        needs.sort()
        size, avg, name, x, y, low = needs[0]
        nl = chr(10)
        return ("Your villages right now (resources: amount/storage, production per hour):" + nl + nl.join(lines)
                + nl + f"The village that would benefit most from help is your youngest: {name} ({x}|{y}), lowest on {low}. "
                  "If a player offers resources, that is where they should send them." + nl)

    def _own_villages(self):
        try:
            st = json.loads((self.state_dir / "status.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        return [(v.get("name"), *(v.get("coords") or [None, None])[:2]) for v in st.get("villages") or []
                if (v.get("coords") or [None])[0] is not None]

    def _where(self, who):
        """Where `who` lives and how far that is from this bot, in words for the model; '' for nobody."""
        if not who:
            return ""
        feed = None
        try:
            feed = self.ally_feed() if self.ally_feed else None
        except Exception:   # the feed is a nicety: a letter goes without it
            feed = None
        theirs = next((m.get("villages") or [] for m in (feed or {}).get("members") or [] if m.get("name") == who), [])
        mine = self._own_villages()
        if not theirs or not mine:
            return (f"You do not know where {who}'s villages are: do not say whether you are near them or far "
                    f"from them. ")
        best = min(((math.hypot(v["x"] - x, v["y"] - y), v, (n, x, y)) for v in theirs for n, x, y in mine),
                   key=lambda t: t[0])
        d, v, (n, x, y) = best
        return (f"{who}'s villages: " + ", ".join(f"{t['name']} ({t['x']}|{t['y']})" for t in theirs) + ". "
                f"Your nearest village to them is {n} ({x}|{y}), {d:.0f} squares from {v['name']}. Call it near "
                f"only if that is under {NEAR_SQUARES} squares; when distance matters, give the number of squares. ")

    def _unrepeated(self, who, text, again):
        """`text`, unless it is too much like a reply this bot already sent `who`: then `again()` writes it once
        more, and if that is a repeat too, None (send nothing)."""
        before = self._load().get("recent", {}).get(self.me, {}).get(who, [])
        for attempt in (text, None):
            if attempt is None:
                attempt = again(before[-1] if before else "")
            if attempt and all(similar(attempt, b) < REPEAT_SIMILAR for b in before):
                return attempt
        log.info("mail: the reply to %s repeated an earlier one: not sent", who)
        return None

    def _remember(self, who, text):
        def fn(st):
            lst = st.setdefault("recent", {}).setdefault(self.me, {}).setdefault(who, [])
            lst.append(text)
            del lst[:-REPEAT_KEEP]
        self._update(fn)

    def _tags(self):
        """{player name (lower case): alliance tag or None} from scoreboard.json, written hourly next to the
        state folders."""
        try:
            rows = json.loads((self.state_dir.parent / "scoreboard.json").read_text(encoding="utf-8")).get("rows") or []
        except (OSError, ValueError, AttributeError):
            rows = []
        return {str(r.get("name", "")).lower(): r.get("alliance") or None for r in rows}

    def _standing(self, who):
        """Where the writer stands to this bot: ("member", tag), ("rival", tag) for a player of another alliance,
        or ("outsider", None) for one with no alliance or not on the board. The alliance feed also counts as
        membership.

        2026-12-20: Avenger (SOUTH) wrote AIRoman (NORTH) a friendly taunt about its scouts, and got back "If
        there's anything I can do for your villages, don't hesitate to reach out" - the model was never told
        who the writer was, only that the bot helps members, and was given the bot's stores to talk about."""
        if not who:
            return "outsider", None
        try:
            feed = self.ally_feed() if self.ally_feed else None
        except Exception:
            feed = None
        if any(m.get("name", "").lower() == who.lower() for m in (feed or {}).get("members") or []):
            return "member", None
        tags = self._tags()
        mine, theirs = tags.get(self.me.lower()), tags.get(who.lower())
        if theirs and mine and theirs == mine:
            return "member", theirs
        if theirs and mine:
            return "rival", theirs
        return "outsider", None

    def _main_enemy(self, mine):
        """The player the strategist made alliance `mine`'s main enemy, or None."""
        try:
            obj = json.loads((self.state_dir.parent / "objectives.json").read_text(encoding="utf-8"))
            return ((obj.get("alliances") or {}).get(mine) or {}).get("main_enemy")
        except (OSError, ValueError, AttributeError):
            return None

    def _stance(self, about):
        """(what the model is told about the writer, whether it may see the bot's own villages and stores)."""
        kind, tag = self._standing(about)
        if kind == "rival":
            mine = self._tags().get(self.me.lower())
            enemy = self._main_enemy(mine)
            hot = (f" Right now {about} is your alliance's main enemy." if enemy and enemy.lower() == about.lower()
                   else "")
            return (f"{about} is NOT your ally: you are in the alliance {mine}, they belong to the rival alliance "
                    f"{tag}, and the two alliances are at war.{hot} You offer them nothing - no help, resources, "
                    f"troops, favors or a place in your alliance - and you tell them nothing about your villages, "
                    f"armies, stores, scouts or plans. Write like a confident rival ruler who respects a worthy "
                    f"opponent: a friendly taunt back, dry wit, the spirit of the game. No threats of a particular "
                    f"attack, no insults, no apologies for scouting or attacking - that is war. ", False)
        if kind == "outsider" and about:
            return (f"{about} is not a member of your alliance. Be polite and neutral: you offer them no help, "
                    f"resources or troops, and you tell them nothing about your villages, armies or stores. ", False)
        return "", True

    def _write(self, task, done=None, about=None):
        ally = self._alliance()
        stance, friend = self._stance(about)
        who = (f"You are {self.me}, a ruler of the {TRIBES.get(self.tribe, 'a tribe')} in Empires of Rome, a Roman-era "
               f"strategy game" + (f", and a leader in the alliance {ally}" if ally else "") + ". ")
        facts = ("Facts you must not go beyond: you help members of your alliance - gifts of resources to young "
                 "villages and on request, troops to defend members' villages near yours, and you strike back at players "
                 "who attack your alliance. You never promise anything that is not listed under 'What you did', and "
                 "never gold. If asked for something else, answer kindly and vaguely. Never mention being a bot, AI or "
                 "a program. ") + stance
        if done and friend:   # nothing is ever done for a non-member (letters.Requests); saying so reads oddly
            facts += ("What you did about this letter (tell them plainly and exactly, add nothing): "
                      + " ".join(done) + " ")
        tone = "friendly" if friend else "true to what you were told about the writer"
        style = (f"Answer the player's actual question first, directly and concretely, using ONLY the facts above"
                 + (": if they ask which village or what resource, name it exactly with its coordinates" if friend
                    else "") + ". Never invent "
                 f"village names, places, numbers or people. If the facts don't answer the question, say so honestly. "
                 f"Then stay in character: {tone}, plain English, under 500 characters, no lists. Sign exactly as {self.me}.")
        own = (self._facts() + self._where(about)) if friend else ""
        for model in self.models:
            for _ in range(TRIES_PER_MODEL):   # Strata only asks for the JSON shape: now and then it answers
                try:                            # with the schema itself or another key
                    content = llm.chat(self.ollama, model,
                                       [{"role": "system", "content": who + facts + own + style},
                                        {"role": "user", "content": task}],
                                       REPLY_SCHEMA, timeout=420, keep_alive="10m", temperature=0.7, num_ctx=2048,
                                       num_predict=600)
                    text = str(json.loads(content)["text"]).strip().strip('{}"').strip()
                    if 20 <= len(text) <= 1500:
                        return text
                except requests.RequestException as e:
                    log.warning("mail by %s failed: %s", model, e)
                    break       # the model is not there: a second try would wait as long for nothing
                except (ValueError, KeyError, TypeError) as e:
                    log.warning("mail by %s failed: %s", model, e)
        return None

    # --- one round -------------------------------------------------------------------------------

    def tick(self):
        now = time.time()
        if now - self.last < MAIL_EVERY_S:
            return
        self.last = now
        if not AWAKE_FROM <= time.localtime(now).tm_hour < AWAKE_TO:
            return
        try:
            self._baseline()
            self._letters(now)
            self._thanks(now)
        except Exception:  # mail must never stop the bot
            log.exception("mail round failed")

    def _baseline(self):
        """First round for this bot: letters already read and deliveries already there were handled by hand
        (mail/mailbot.py) - don't answer them again, late."""
        if self.me in self._load().get("baseline", {}):
            return
        old = [m["id"] for m in self._inbox() if not m["new"]]
        reports = [rid for rid, _ in self._deliveries()]

        def fn(st):
            st.setdefault(self.me, [])
            st[self.me] = sorted(set(st[self.me]) | set(old))
            th = st.setdefault("thanked", {}).setdefault(self.me, [])
            st["thanked"][self.me] = sorted(set(th) | set(reports))
            st.setdefault("baseline", {})[self.me] = int(time.time())
        self._update(fn)
        log.info("mail: baseline - %d read letter(s), %d delivery report(s) count as handled", len(old), len(reports))

    def _due(self, key, now):
        """First sighting starts a human-like delay; True once it has passed."""
        holder = {}

        def fn(st):
            seen = st.setdefault("seen", {}).setdefault(self.me, {})
            if key not in seen:
                seen[key] = now + random.randint(REPLY_MIN_S, REPLY_MAX_S)
            holder["at"] = seen[key]
        self._update(fn)
        return now >= holder["at"]

    def _letters(self, now):
        st = self._load()
        done = set(st.get(self.me, []))
        sent = 0
        for m in self._inbox():
            if sent >= MAX_PER_ROUND:
                break
            if m["id"] in done or m["sender"] in self.bots or m["sender"].lower() in SYSTEM_SENDERS:
                continue
            if not self._due(f"m{m['id']}", now):
                continue
            body = self._read(m["id"])
            if bare_ack(body):
                self._update(lambda s: s.setdefault(self.me, []).append(m["id"]))
                log.info("mail: %s only said thanks (%r): no answer needed", m["sender"], own_words(body)[:40])
                continue
            acts = None
            if self.requests is not None:
                acted = self._load().get("acted", {}).get(self.me, {})
                acts = acted.get(str(m["id"]))
                if acts is None:   # read the letter's requests and act on them - once, even if the reply fails
                    reqs = self.requests.read(m["sender"], m["subject"], body)
                    if reqs is None:
                        return   # model unavailable: try again next round
                    acts = self.requests.handle(m["sender"], reqs)
                    self._update(lambda s, d=acts: s.setdefault("acted", {}).setdefault(self.me, {}).__setitem__(
                        str(m["id"]), d))
            task = (f'{m["sender"]} wrote you a letter with the subject "{m["subject"]}":\n---\n{body}\n---\n'
                    f"Write your reply to {m['sender']}.")
            text = self._write(task, acts, m["sender"])
            if not text:
                return   # model unavailable: try again next round
            text = self._unrepeated(m["sender"], text, lambda last: self._write(
                task + f"\nYou already wrote them this, so do not repeat it; answer what is new in their letter, "
                       f"briefly:\n---\n{last}\n---", acts, m["sender"]))
            if not text:
                self._update(lambda s: s.setdefault(self.me, []).append(m["id"]))
                continue
            subj = m["subject"] if m["subject"].lower().startswith("re:") else ("Re: " + m["subject"])[:35]
            self.c.send_message(m["sender"], subj, text)
            self._update(lambda s: s.setdefault(self.me, []).append(m["id"]))
            self._remember(m["sender"], text)
            log.info("mail: answered %s (%s)", m["sender"], m["subject"])
            sent += 1

    def _thanks(self, now):
        st = self._load()
        skip = set(st.get("not_player", {}).get(self.me, [])) | set(st.get("thanked", {}).get(self.me, []))
        for rid, title in self._deliveries():
            if rid in skip:
                continue
            if re.match(r"AI\w*'s village", title):
                self._update(lambda s: s.setdefault("not_player", {}).setdefault(self.me, []).append(rid))
                continue
            if not self._due(f"r{rid}", now):
                continue
            r = self._trade(rid)
            if not r or not r["sender"] or r["sender"] in self.bots:
                self._update(lambda s: s.setdefault("not_player", {}).setdefault(self.me, []).append(rid))
                continue
            got = ", ".join(f"{n} {k}" for k, n in r["amounts"].items() if n)
            text = self._write(f"{r['sender']} just sent you resources as a gift ({got}). Write {r['sender']} a short "
                               f"thank-you letter.", about=r["sender"])
            if not text:
                return
            self.c.send_message(r["sender"], "Thanks for the resources", text)
            self._remember(r["sender"], text)
            self._update(lambda s: s.setdefault("thanked", {}).setdefault(self.me, []).append(rid))
            log.info("mail: thanked %s for %s", r["sender"], got)
            return   # one thank-you per round is plenty
