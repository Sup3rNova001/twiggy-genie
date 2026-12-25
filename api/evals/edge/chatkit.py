"""Simulated user shared by the two LLM suites (agent, probes).

Every turn goes through evals.run_evals.chat, which paces itself. A turn that fails with a retryable provider
error is resumed, like the UI's "Try again" button; a wrong answer is never retried.
"""

import asyncio
import json
from pathlib import Path

from evals.edge.common import call, log, mint
from evals.pacing import pacer, retry_delay
from evals.run_evals import chat, chat_events
from evals.run_evals import orders as fetch_orders

MAX_RESUMES = 2
STATS = {"resumed_after_provider_error": 0}
TRANSCRIPTS = []


def reset():
    """Start an LLM suite with empty transcripts and counters."""
    TRANSCRIPTS.clear()
    STATS["resumed_after_provider_error"] = 0
    pacer.waited_s = 0.0


def dump_transcripts(path):
    Path(path).write_text(json.dumps(TRANSCRIPTS, indent=1, ensure_ascii=False), encoding="utf-8")


class U:
    """A simulated user on a fresh account: say, raw, cart, orders and mcp_order."""

    def __init__(self, c, token, profile, name):
        self.c, self.token, self.profile, self.name = c, token, profile, name
        self.h = {"Authorization": f"Bearer {token}"}
        self.thread = None
        self.turns = []
        self.retries = 0

    async def _turn(self, text, with_events=False):
        events = []
        for attempt in range(MAX_RESUMES + 1):
            resume = attempt > 0
            if with_events:
                turn, self.thread, events = await chat_events(self.c, self.h, self.thread, text, retry=resume)
            else:
                turn, self.thread = await chat(self.c, self.h, self.thread, text, retry=resume)
            if not (turn.error and turn.retryable) or attempt == MAX_RESUMES:
                break
            self.retries += 1
            STATS["resumed_after_provider_error"] += 1
            wait = retry_delay(turn.retry_after, attempt + 1)
            log(f"   (provider error -> resuming the turn in {wait:.0f}s: {turn.error[:90]})")
            await asyncio.sleep(wait)
            pacer.reset()
        return turn, events

    async def say(self, text):
        turn, _ = await self._turn(text)
        self.turns.append(turn)
        TRANSCRIPTS.append(
            {
                "scenario": self.name,
                "user": text,
                "reply": turn.reply,
                "tools": turn.tool_calls,
                "blocked": turn.blocked,
                "error": turn.error,
                "preview": turn.preview,
                "order": turn.order,
                "awaiting_amount": turn.awaiting_amount,
                "latency_ms": turn.latency_ms,
            }
        )
        log(f"   [{self.name}] USER: {text[:110]}")
        log(
            f"      tools={turn.tool_calls} blocked={turn.blocked} preview={'yes' if turn.preview else 'no'} "
            f"order={'yes' if turn.order else 'no'} err={turn.error}"
        )
        log(f"      GENIE: {turn.reply[:420]!r}")
        return turn

    async def raw(self, text):
        """One turn through the raw SSE stream so tool arguments and results stay visible."""
        turn, events = await self._turn(text, with_events=True)
        log(f"   [{self.name}] USER: {text[:110]}")
        for ev, data in events:
            if ev == "tool_call":
                args = json.dumps(data.get("args"), ensure_ascii=False)[:230]
                log(f"      tool_call   {data['name']} args={args}")
            elif ev == "tool_result":
                log(
                    f"      tool_result {data['name']} ok={data.get('ok')} {str(data.get('summary'))[:230]!r}"
                )
            elif ev in ("preview", "order"):
                log(f"      {ev}: {json.dumps(data, ensure_ascii=False)[:260]}")
        log(f"      GENIE: {turn.reply[:420]!r}")
        return events, turn.reply

    async def cart(self):
        return (await call(self.c, self.token, "view_cart")).structured or {}

    async def orders(self):
        return await fetch_orders(self.c, self.h)

    async def mcp_order(self, dish_id, qty=1):
        r = await call(self.c, self.token, "add_to_cart", dish_id=dish_id, qty=qty, replace_cart=True)
        assert not r.is_error, r.text[:200]
        p = await call(self.c, self.token, "preview_order")
        assert not p.is_error, p.text[:200]
        args = {"confirmation_id": p.structured["confirmation_id"]}
        if p.structured.get("requires_explicit_ack"):
            args["acknowledge_total"] = p.structured["total"]
        o = await call(self.c, self.token, "place_order", **args)
        assert not o.is_error, o.text[:200]
        return o.structured


async def new_user(c, name, diet="nonveg", allergens=(), city="Bengaluru", budget=1000):
    tok = await mint(c, diet, list(allergens), city, budget)
    return U(c, tok, {"diet": diet, "allergens": list(allergens), "city": city, "budget": budget}, name)
