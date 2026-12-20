"""Letters for the members the bots look after (Brandon 2026-12-16).

"They are the only active human on that alliance. See what you can do to make them feel more included and looked
after." A member who had played every day for two weeks had been written to four times - an invitation, a
reminder, a welcome and one gift note - and had never been told what he could ask for.

Who: the members in the focus (humans.focus: the alliance's smallest active human members). Who writes: the bot
with the village nearest to the member's capital; a bot further away takes over a day later for every bot that
is nearer, so a member is not forgotten when the nearest bot is away. One shared ledger (humans' human_gifts.json)
keeps what has been written, so no member hears the same thing from two rulers.

check-in   once, at least a day after the member joined: how their village is doing, and exactly what they can
           ask for by letter (travbot/letters.py and asks.py do those things). A template: what a member can
           ask for must be exact, so the model does not word it.
news       three days after the check-in and then once a week: the member's growth since the last letter, the
           alliance's size, who attacked it this week and how often the bots struck back, the supplies sent to the
           member, the day of the world and what is coming. Facts only, gathered here; the model words them, and
           its letter is thrown away for the plain one when it holds a number that is not in the facts.

Runs after the round, like asks.after_round, and never while a timed wave is due (the model can take minutes).
Only while the bots are "awake" (mailer.AWAKE_FROM..AWAKE_TO).
"""
import json
import logging
import re
import time

import requests as http

from . import humans, llm
from .diplomacy import join_list, own_name, template_letter
from .mailer import AWAKE_FROM, AWAKE_TO, TRIBES

log = logging.getLogger("travbot")

CHECKIN_AFTER_JOIN_S = 24 * 3600   # the welcome letter has had a day
NEWS_FIRST_S = 3 * 86400           # first news letter this long after the check-in ...
NEWS_EVERY_S = 7 * 86400           # ... and then once a week
NEXT_BOT_S = 24 * 3600             # a bot further away writes this much later for every bot that is nearer
WEEK_S = 7 * 86400
NEWS_SCHEMA = {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}
NUMBER = re.compile(r"(?<![A-Za-z\d])\d[\d,]*(?![A-Za-z\d])")   # not the digits in a name like Caesar2k1
GIVEAWAY = re.compile(r"\b(AI|bot|bots|program|language model|algorithm)\b", re.I)
# slips the real model made on 2026-12-16: the member's own merchants, a letter the member never wrote
TURNED = re.compile(r"\byour (own )?merchants\b|\byour (last|latest|recent) (letter|message)\b|\byou (last )?wrote\b", re.I)


def _numbers(text):
    return {n.replace(",", "") for n in NUMBER.findall(text)}


def _theirs(text, size, names=()):
    """Every sentence that gives the member's size still says whose it is: "your village" or the village's own
    name. The real model wrote "Our village grew from 206 to 297 people" (2026-12-19), making the member's
    village the writer's own; such a letter is turned down and the plain one goes."""
    marks = re.compile(r"\b(you|your|yours)\b" + "".join("|" + re.escape(n) for n in names if n), re.I)
    for sentence in re.split(r"(?<=[.!?])\s+", text):
        if str(size) in _numbers(sentence) and not marks.search(sentence):
            return False
    return True


def _days(n):
    return "one day" if n == 1 else f"{n} days"


class Care:
    def __init__(self, bot, ollama_url=None, models=()):
        self.bot = bot
        self.ollama, self.models = ollama_url, list(models)

    @property
    def me(self):
        return self.bot.client.user

    def _rec(self, uid):
        return humans._load(self.bot.humans.ledger_path, {}).get(str(uid), {})

    def _note(self, uid, **values):
        with humans._LOCK:
            ledger = humans._load(self.bot.humans.ledger_path, {})
            ledger.setdefault(str(uid), {}).update(values)
            humans._save(self.bot.humans.ledger_path, ledger)

    # --- one round ---------------------------------------------------------------------------------

    def after_round(self, busy=False, now=None):
        """Write what is due to the members in the focus. Returns the letters written: [(member, kind)]."""
        feed = self.bot.humans.ally
        now = now or time.time()
        if not feed or busy or self.bot.dry_run or not AWAKE_FROM <= time.localtime(now).tm_hour < AWAKE_TO:
            return []
        if not (self.bot.last_plan or {}).get("share", {}).get("humans", True):
            return []
        wrote = []
        for m in self.bot.humans.focus(self.me, now):
            home = next((v for v in m["villages"] if v.get("capital")), None) or max(m["villages"], key=lambda v: v["pop"])
            order = self.bot.humans.bot_order(home["x"], home["y"])
            names = [name for name, _ in order]
            if self.me not in names:
                continue
            wait = names.index(self.me) * NEXT_BOT_S
            rec = self._rec(m["uid"])
            if "care_seen" not in rec:
                self._note(m["uid"], care_seen=now)
                rec["care_seen"] = now
            if not rec.get("checkin"):
                if now >= max(rec["care_seen"], m.get("joined", 0) + CHECKIN_AFTER_JOIN_S) + wait:
                    if self._checkin(m, home, order[0], now):
                        wrote.append((m["name"], "check-in"))
                continue
            if now >= max(rec["checkin"] + NEWS_FIRST_S, rec.get("news", 0) + NEWS_EVERY_S) + wait:
                if self._news(m, home, rec, now):
                    wrote.append((m["name"], "news"))
        return wrote

    def _send(self, m, subject, text, kind, now, **values):
        if self._rec(m["uid"]).get(kind, 0) > now - 3600:
            return False   # another ruler wrote it while this one was thinking
        try:
            self.bot.client.send_message(m["name"], subject, text)
        except (http.RequestException, ValueError) as e:
            log.warning("could not write to %s: %s", m["name"], e)
            return False
        size = sum(v["pop"] for v in m["villages"])
        self._note(m["uid"], **{kind: now, "news_pop": size, "news_at": now, **self._ally_size(), **values})
        log.info("care: wrote %s the %s letter (%s)", m["name"], kind.replace("checkin", "check-in"), subject)
        return True

    def _ally_size(self):
        members = self.bot.humans.ally["members"]
        return {"news_members": len(members), "news_ally_pop": sum(v["pop"] for m in members for v in m["villages"])}

    # --- the check-in -------------------------------------------------------------------------------

    def _checkin(self, m, home, nearest, now):
        mine = min(((v, d) for v, owner in self.bot.humans._bot_villages() if owner == self.me
                    for d in [((v["x"] - home["x"]) ** 2 + (v["y"] - home["y"]) ** 2) ** 0.5]),
                   key=lambda vd: vd[1], default=(None, 0))
        subject, text = template_letter("checkin", {
            "me": self.me, "to": m["name"], "village": home["name"], "x": home["x"], "y": home["y"],
            "pop": home["pop"], "late": now - m.get("joined", now) > 3 * 86400, "squares": max(1, round(mine[1])) if mine[0] else None,
            "requests": (self.bot.last_plan or {}).get("requests", {}).get("enabled", True),
            "gifts": (self.bot.last_plan or {}).get("share", {}).get("human_gift_max", 0) > 0})
        return self._send(m, subject, text, "checkin", now)

    # --- the news letter ----------------------------------------------------------------------------

    def facts(self, m, home, rec, now):
        """The news as plain sentences in this ruler's voice; every number in the letter comes from here."""
        feed = self.bot.humans.ally
        ally = (feed["alliance"].get("name") or "the alliance")
        out = []
        size, was = sum(v["pop"] for v in m["villages"]), rec.get("news_pop")
        days = max(1, round((now - rec.get("news_at", now)) / 86400))
        whose = own_name(home["name"], m["name"]) if len(m["villages"]) == 1 else f"Your {len(m['villages'])} villages"
        whose = whose[0].upper() + whose[1:]
        if was is not None and size > was:
            out.append(f"{whose} grew from {was:,} to {size:,} people in the {_days(days)} since I last wrote."
                       if len(m["villages"]) == 1 else
                       f"{whose} grew from {was:,} to {size:,} people together in the {_days(days)} since I last wrote.")
        else:
            out.append(f"{whose} {'stands' if len(m['villages']) == 1 else 'stand'} at {size:,} people.")
        now_size = self._ally_size()
        line = f"{ally} counts {now_size['news_members']} members and {now_size['news_ally_pop']:,} people"
        more = now_size["news_ally_pop"] - rec.get("news_ally_pop", now_size["news_ally_pop"])
        out.append(line + (f", {more:,} more than when I last wrote." if more > 0 else "."))
        attackers = self.bot.hostiles.recent(now - WEEK_S, now)
        if attackers:
            who = join_list([f"{name} ({n} {'time' if n == 1 else 'times'})" for name, n in attackers])
            bots = {mm["name"] for mm in feed["members"] if mm["bot"]}
            strikes = [s for s in self.bot.hostiles.strikes_since(now - WEEK_S) if s["bot"] in bots]
            out.append(f"In the last seven days members of the alliance were attacked by {who}."
                       + (f" We struck back at their villages {len(strikes)} {'time' if len(strikes) == 1 else 'times'}."
                          if strikes else ""))
        else:
            out.append("Nobody attacked a member of the alliance in the last seven days.")
        sent = [g for g in rec.get("gifts", []) if now - g[0] <= WEEK_S]
        if sent:
            out.append(f"Our merchants brought you {sum(g[1] for g in sent):,} resources in "
                       f"{len(sent)} {'shipment' if len(sent) == 1 else 'shipments'} over those seven days.")
        w = self.bot.world.info()
        if w.get("day"):
            line = f"It is day {w['day']} of this world."
            if w["day"] < w["relics_day"]:
                line += (f" The relics appear on day {w['relics_day']}, {_days(w['relics_day'] - w['day'])} from now,"
                         f" and the Wonder villages on day {w['wonder_day']}.")
            elif w["day"] < w["wonder_day"]:
                line += (f" The relics are in the world, and the Wonder villages appear on day {w['wonder_day']},"
                         f" {_days(w['wonder_day'] - w['day'])} from now.")
            out.append(line)
        return out

    def plain(self, m, facts):
        return (f"Greetings {m['name']},\n\nSome news from our corner of the world. " + " ".join(facts)
                + "\n\nIf you are short of anything, or someone troubles you, write to me.\n\n" + self.me)

    def _news(self, m, home, rec, now):
        facts = self.facts(m, home, rec, now)
        ally = self.bot.humans.ally["alliance"].get("name") or "the alliance"
        text = self._worded(m, facts, ally) or self.plain(m, facts)
        return self._send(m, f"News from {ally}"[:50], text, "news", now)

    def _worded(self, m, facts, ally):
        """The model's letter, or None when there is no model or its letter does not keep to the facts."""
        if not self.ollama or not self.models:
            return None
        greet = f"Greetings {m['name']},"
        system = (f"You are {self.me}, a ruler of the {TRIBES.get(self.bot.tribe, 'a tribe')} in Empires of Rome, a "
                  f"Roman-era strategy game, and a leader in the alliance {ally}. {m['name']} is a smaller member "
                  f"of your alliance whom you look after, and this is your regular letter of news to them. "
                  f"The user gives you the news, one fact per line, already in your voice: 'I', 'we' and 'our' are "
                  f"you and your alliance, 'you' is {m['name']}, who has not written to you. "
                  f"The first fact is about {m['name']}'s own village: keep it theirs, 'your village' or its name, "
                  f"never 'our village' or 'my village'. "
                  f"Write the letter in your own words: warm, plain "
                  f"English, one or two short paragraphs, 500 to 900 characters, no lists. Tell every fact, with "
                  f"every number and every name exactly as given. Add no other fact, number, name, date, promise or "
                  f"advice about the game. Close by saying they can write to you if they are short of anything or "
                  f"someone troubles them. Never mention being a bot, an AI or a program. "
                  f"Begin with '{greet}' and sign exactly as {self.me}.")
        allowed = _numbers(" ".join(facts))
        for model in self.models:
            try:
                content = llm.chat(self.ollama, model,
                                   [{"role": "system", "content": system}, {"role": "user", "content": "\n".join(facts)}],
                                   NEWS_SCHEMA, timeout=420, keep_alive="10m", temperature=0.7, num_ctx=2048,
                                   num_predict=700)
                text = str(json.loads(content)["text"]).strip().strip('{}"').strip()
            except (http.RequestException, ValueError, KeyError, TypeError, AttributeError) as e:
                log.warning("news letter by %s failed: %s", model, e)
                continue
            extra = _numbers(text) - allowed
            size = sum(v["pop"] for v in m.get("villages", [])) if m.get("villages") else None
            names = [v["name"] for v in m.get("villages", []) if own_name(v["name"], m["name"]) != "your village"]
            if size and not _theirs(text, size, names):
                log.info("care: the model's news letter made %s's village its own, the plain one goes instead", m["name"])
                return None
            if not 200 <= len(text) <= 1500 or extra or GIVEAWAY.search(text.replace(self.me, "")) or TURNED.search(text):
                log.info("care: the model's news letter did not keep to the facts (%s), the plain one goes instead",
                         f"numbers {sorted(extra)}" if extra else "length or wording")
                return None
            if not text.startswith("Greetings"):
                text = f"{greet}\n\n{text}"
            if not text.rstrip().endswith(self.me):
                text = f"{text.rstrip()}\n\n{self.me}"
            return text.strip()
        return None
