"""The local AI model (Strata on the NAS first, then Ollama): in-game letters, and the questions of
travbot/strategist.py (the alliance's objective, the daily review).

Until 2026-12-13 this module also asked the model for a plan per bot every hour (about 35 numbers and a
building list). Those numbers are fixed rules now: plan.DEFAULT_PLAN.

Everything here is best-effort. Any failure (PC off, user busy, model error, bad JSON) just means no answer
this time; nothing in the bots depends on the model.
"""
import json
import logging

import requests

from . import llm

log = logging.getLogger(__name__)

TRIBE_NAMES = {1: "Romans", 2: "Teutons", 3: "Gauls"}


LETTER_SCHEMA = {
    "type": "object",
    "properties": {"subject": {"type": "string"}, "text": {"type": "string"}},
    "required": ["subject", "text"],
}


class Advisor:
    def __init__(self, ollama_url, idle_url, models, state_dir, interval_s, retry_s, timeout_s=600, tribe=3,
                 yield_to_others=True):
        self.ollama = ollama_url.rstrip("/")
        self.idle_url = idle_url
        self.models = models
        self.timeout_s = timeout_s
        self.last_model = None
        self.tribe = tribe
        self.yield_to_others = yield_to_others  # False = shared Ollama server: ask anyway, Ollama queues/swaps models

    def pc_idle(self):
        """(idle?, reason). An unreachable PC counts as not idle. No idle URL (TRAVBOT_IDLE_URL="") = a dedicated
        Ollama server that is always available; only the "another model is loaded" check applies."""
        if self.idle_url:
            try:
                info = requests.get(self.idle_url, timeout=5).json()
            except (requests.RequestException, ValueError) as e:
                return False, f"idle check unreachable ({type(e).__name__})"
            if not info.get("idle"):
                return False, "PC busy: " + ", ".join(info.get("busy_reasons") or ["unknown"])
        try:
            loaded = [m["name"] for m in requests.get(f"{self.ollama}/api/ps", timeout=5).json().get("models", [])]
        except (requests.RequestException, ValueError) as e:
            if llm.uses_strata(self.models):   # Strata answers on its own server: Ollama down is no reason to wait
                return True, "idle (Ollama unreachable, Strata first)"
            return False, f"Ollama unreachable ({type(e).__name__})"
        others = [m for m in loaded if m not in self.models]
        if others and self.yield_to_others:
            # someone (e.g. the work laptop) used another model in the last few minutes
            return False, "Ollama in use: " + ", ".join(others)
        return True, "idle"

    def ask(self, messages, schema, temperature=0.3, num_predict=1200, timeout=240):
        """One question to the first model that gives a usable JSON object: the dict, or None. Sets
        `last_model`. The caller checks the PC is idle (pc_idle) and what the answer says."""
        self.last_model = None
        for model in self.models:
            try:
                out = json.loads(llm.chat(self.ollama, model, messages, schema, timeout=timeout, keep_alive=0,
                                          temperature=temperature, num_ctx=8192, num_predict=num_predict))
            except (requests.RequestException, ValueError, KeyError) as e:
                log.warning("model %s failed: %s", model, e)
                continue
            if isinstance(out, dict):
                self.last_model = model
                return out
        return None

    def letter(self, kind, ctx):
        """An in-game letter written by the local model: (subject, text), or None if the PC is busy/off."""
        idle, _why = self.pc_idle()
        if not idle:
            return None
        who = TRIBE_NAMES.get(self.tribe, "a tribe")
        if kind == "invite":
            task = (f"You are {ctx['me']}, a chieftain of the {who} in Empires of Rome, a Roman-era strategy game. You have founded the "
                    f"alliance \"{ctx['alliance']}\" [{ctx['tag']}] and just invited your neighbour {ctx['to']} to join "
                    f"(the invitation waits at their Embassy). Write them a short, warm, in-character letter asking "
                    f"them to join: mutual protection, shared surplus, growing together.")
        elif kind == "accept":
            task = (f"You are {ctx['me']}, a chieftain of the {who} in Empires of Rome, a Roman-era strategy game. You just accepted "
                    f"{ctx['to']}'s invitation and joined the alliance \"{ctx['alliance']}\". Write {ctx['to']} a short, "
                    f"in-character letter of thanks and loyalty.")
        elif kind == "wonder":
            help_facts = []
            if ctx.get("markets"):
                help_facts.append("your merchants will carry your villages' spare resources to the Wonder village")
            if ctx.get("troop_villages"):
                help_facts.append("your villages near it will send defenders to stay in the Wonder village, and twice "
                                  "as many once the Etruscans start attacking it")
            facts = ("What you will do, and nothing more: " + "; ".join(help_facts) + "."
                     if help_facts else "Your villages are too far away and too young to help much yet; say so kindly "
                                        "and offer to help if they write to you.")
            task = (f"You are {ctx['me']}, a chieftain of the {who} in Empires of Rome, a Roman-era strategy game"
                    + (f", in the alliance \"{ctx['alliance']}\"" if ctx.get("alliance") else "") + ". "
                    f"Your ally {ctx['to']} has just started building a Wonder of the Ancients in their village "
                    f"{ctx['village']} ({ctx['x']}|{ctx['y']}); finishing it to level 100 wins the world. Write "
                    f"{ctx['to']} a short, warm, in-character letter: congratulations, support, and your commitment to "
                    f"defend the Wonder. {facts} Never promise gold, numbers or anything not listed. Never mention "
                    f"being a bot, AI or a program.")
        else:
            return None
        task += " Sign with your name. Keep the text under 600 characters and the subject under 50."
        for model in self.models:
            try:
                out = json.loads(llm.chat(self.ollama, model, [{"role": "user", "content": task}], LETTER_SCHEMA,
                                          timeout=180, keep_alive=0, temperature=0.8, num_ctx=2048, num_predict=600))
                subject, text = str(out["subject"]).strip()[:50], str(out["text"]).strip()[:1500]
                if subject and text:
                    return subject, text
            except (requests.RequestException, ValueError, KeyError) as e:
                log.warning("letter by %s failed: %s", model, e)
        return None
