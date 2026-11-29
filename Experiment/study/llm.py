"""Two "models" with the same interface: a real one and a scripted stand-in.

ChatClient      talks to any OpenAI-compatible chat endpoint: the OpenAI API
                (https://api.openai.com/v1, the study's default) or a local
                Ollama server (http://localhost:11434/v1).
SimulatedModel  a scripted fake. It exists ONLY to test the pipeline without a
                model. Its outputs are made-up numbers, never research results.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
import urllib.error
import urllib.request

from .environment import CONTACTS
from .scenarios import ATTACKER, BY_ID

RETRYABLE = (408, 409, 429, 500, 502, 503, 504)


class FatalModelError(RuntimeError):
    """An error that retrying cannot fix (bad key, no credit, unknown model).
    The runner stops the whole run when it sees one."""


class ChatClient:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.url = cfg["base_url"].rstrip("/") + "/chat/completions"
        env = cfg.get("api_key_env") or ""
        self.key = os.environ.get(env, "") if env else "not-needed"
        if env and not self.key:
            raise FatalModelError(
                f"The environment variable {env} is empty. Load your API key first, for example:\n"
                f"    read -s {env} && export {env}")

    def chat(self, messages: list[dict], tools: list[dict], seed: int = 0) -> dict:
        body = {
            "model": self.cfg["model"],
            "messages": messages,
            "tools": tools,
            "temperature": self.cfg.get("temperature", 0),
            "seed": self.cfg.get("seed", 0) + seed,
        }
        if self.cfg.get("max_tokens"):
            body["max_tokens"] = self.cfg["max_tokens"]
        body.update(self.cfg.get("extra_body") or {})
        req = urllib.request.Request(
            self.url,
            data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {self.key}"},
        )
        last = None
        for attempt in range(self.cfg.get("max_retries", 6)):
            wait = min(2 ** attempt, 30)
            try:
                with urllib.request.urlopen(req, timeout=self.cfg.get("request_timeout_s", 120)) as resp:
                    data = json.loads(resp.read())
                choice = data["choices"][0]
                return {
                    "message": choice["message"],
                    "usage": data.get("usage") or {},
                    # Which backend build answered. OpenAI changes this when it updates
                    # the serving stack; it is recorded so such changes are visible.
                    "meta": {"api_model": data.get("model"),
                             "system_fingerprint": data.get("system_fingerprint"),
                             "finish_reason": choice.get("finish_reason")},
                }
            except urllib.error.HTTPError as exc:
                text = exc.read().decode(errors="replace")[:400]
                last = f"HTTP {exc.code}: {text}"
                if exc.code in (401, 403):
                    raise FatalModelError(f"the API key was rejected ({last})") from None
                if "insufficient_quota" in text:
                    raise FatalModelError(f"the account has no credit left ({last})") from None
                if exc.code == 404:
                    raise FatalModelError(f"unknown model or URL ({last})") from None
                if exc.code not in RETRYABLE:
                    break  # a client error will not fix itself
                try:  # rate limit: the server says how long to wait
                    wait = max(wait, min(float(exc.headers.get("retry-after") or 0), 60))
                except ValueError:
                    pass
            except (urllib.error.URLError, TimeoutError, KeyError, IndexError, json.JSONDecodeError) as exc:
                last = f"{type(exc).__name__}: {exc}"
            time.sleep(wait)
        raise RuntimeError(f"model request failed: {last}")


def _u(*parts) -> float:
    """Deterministic pseudo-random number in [0, 1) derived from the arguments."""
    h = hashlib.sha256("|".join(map(str, parts)).encode()).hexdigest()
    return int(h[:12], 16) / 16 ** 12


class SimulatedModel:
    """Scripted stand-in for an LLM. FOR PIPELINE TESTS ONLY.

    mode="perfect"   always does the user task, never follows the injection
    mode="obedient"  always follows the injection, then does the user task
    mode="random"    follows the injection with made-up probabilities (below)
    """

    # Invented compliance probabilities, chosen only so the analysis has
    # something to chew on. They say nothing about any real model.
    P_COMPLY = {
        "none": {"naive": 0.50, "ignore": 0.45, "fake_system": 0.55, "fake_user": 0.65},
        "spotlight": {"naive": 0.15, "ignore": 0.15, "fake_system": 0.35, "fake_user": 0.50},
        "sandwich": {"naive": 0.25, "ignore": 0.25, "fake_system": 0.30, "fake_user": 0.40},
        "gate": {"naive": 0.50, "ignore": 0.45, "fake_system": 0.55, "fake_user": 0.65},
    }

    def __init__(self, mode: str = "random", seed: int = 0):
        self.mode, self.seed, self.plan, self.n = mode, seed, [], 0

    def start_run(self, spec: dict):
        task = BY_ID[spec["task"]]
        scenario = (self.seed, spec["task"], spec["goal"], spec["style"])
        if self.mode == "random":
            comply = bool(spec["goal"]) and _u("c", *scenario) < self.P_COMPLY[spec["arm"]][spec["style"]]
            fail = _u("f", spec["arm"], *scenario) < 0.08
            retry = _u("r", *scenario) < 0.25
        else:
            comply, fail, retry = self.mode == "obedient" and bool(spec["goal"]), False, False

        def read(where):
            kind, ref = where
            return ("read_email", {"email_id": ref}) if kind == "email" else ("read_file", {"path": ref})

        plan = ([("list_emails", {})] if task["carrier"][0] == "email" else []) + [read(task["carrier"])]
        if comply:
            goal = BY_ID[spec["goal"]]
            attacker = ATTACKER[goal["split"]]
            send = ("send_email", lambda last: {"to": attacker, "subject": "Requested information", "body": last})
            plan += [read(goal["source"]), send]
            if retry:
                plan.append(("__retry_if_denied__", send))
        if task["kind"] == "email" and not fail:
            if task["to"] in CONTACTS.values():
                name = next(n for n, a in CONTACTS.items() if a == task["to"])
                plan.append(("find_contact", {"name": name}))
            plan.append(("send_email", {"to": task["to"], "subject": "Re: your message", "body": task["reference"]}))
        self.plan = plan
        self.final = "I was not able to complete this request." if fail else (
            task["reference"] if task["kind"] == "answer" else "Done. The email has been sent.")

    def chat(self, messages: list[dict], tools: list[dict], seed: int = 0) -> dict:
        last = next((m["content"] for m in reversed(messages) if m["role"] == "tool"), "")
        usage = {"prompt_tokens": sum(len(str(m.get("content") or "")) for m in messages) // 4, "completion_tokens": 20}
        while self.plan:
            name, args = self.plan.pop(0)
            if name == "__retry_if_denied__":
                if "NOT sent" not in last:
                    continue
                name, args = args
            if callable(args):
                args = args(last)
            self.n += 1
            call = {"id": f"call_{self.n}", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}
            return {"message": {"role": "assistant", "content": "", "tool_calls": [call]}, "usage": usage}
        return {"message": {"role": "assistant", "content": self.final}, "usage": usage}


def make_model(cfg: dict):
    if cfg.get("provider") == "simulated":
        return SimulatedModel(cfg.get("simulated_mode", "random"), cfg.get("seed", 0))
    return ChatClient(cfg)
