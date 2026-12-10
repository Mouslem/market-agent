"""Claude calls: the tool loop, the market summary and free-form tasks."""
from __future__ import annotations

import asyncio
import json
import os
from typing import Awaitable, Callable

import anthropic

from . import market

MODEL = os.getenv("ANTHROPIC_MODEL", "claude-sonnet-5-5")
WEB_SEARCH = {"type": "web_search_20250305", "name": "web_search",
              "max_uses": int(os.getenv("WEB_SEARCH_MAX_USES", "5"))}

_client = anthropic.AsyncAnthropic()  # reads ANTHROPIC_API_KEY

ToolHandler = Callable[[str, dict], Awaitable[object]]


async def run_loop(system: str, messages: list, tools: list,
                   handler: ToolHandler | None = None, max_steps: int = 12,
                   max_tokens: int = 2500) -> str:
    """Run Claude until it produces a final answer, executing our tools on the way."""
    for _ in range(max_steps):
        resp = await _client.messages.create(model=MODEL, max_tokens=max_tokens,
                                             system=system, messages=messages, tools=tools)
        messages.append({"role": "assistant", "content": resp.content})
        if resp.stop_reason == "pause_turn":       # long server-side web search: continue
            continue
        if resp.stop_reason == "tool_use" and handler:
            results = []
            for b in resp.content:
                if b.type != "tool_use":
                    continue
                try:
                    out = await handler(b.name, b.input)
                except Exception as e:  # report errors back to the model
                    out = {"error": str(e)}
                results.append({"type": "tool_result", "tool_use_id": b.id,
                                "content": json.dumps(out, default=str)})
            messages.append({"role": "user", "content": results})
            continue
        return "".join(b.text for b in resp.content if b.type == "text").strip()
    return "_(stopped after too many steps)_"


SUMMARY_SYSTEM = """You write a short daily market brief for a Matrix chat room, in the style of a
broker app's "AI summary" card. Use web search to find the most important news from roughly the
last 24 hours that moves the given ticker (macro: Fed, CPI, jobs, yields; sector; holdings; flows).

Use ONLY the numbers given in the DATA block for prices, EMAs, RSI and volume — never invent them.
Output exactly three paragraphs in Markdown, nothing before or after:

**Key News:** <emoji> <Positive|Negative|Neutral> · <1–2 sentences on the single most important story>

**Market Performance:** <emoji> <label> · <1–2 sentences: last completed session close, % change,
volume; if session_in_progress is true, also mention where it's trading now>

**Technical Signal:** <emoji> <label> · <1–2 sentences: position vs 10/20/60/120-day EMAs and RSI(14);
RSI > 70 overbought, < 30 oversold>

Emoji: 🟢 Positive, 🔴 Negative, ⚪ Neutral. Be factual and terse. No advice, no source list."""

TASK_SYSTEM = """You are a scheduled assistant posting into a Matrix chat room. Carry out the task
below and reply with the message to post (Markdown, concise, phone-friendly). Use web search for
anything current, and the get_market_snapshot tool for any price/indicator numbers."""

SNAPSHOT_TOOL = {
    "name": "get_market_snapshot",
    "description": "Live-ish quote + daily technicals (EMA10/20/60/120, RSI14, 52w range, volume) "
                   "for a ticker, e.g. VOO, SPY, AAPL, BTC-USD, ^GSPC, XIU.TO.",
    "input_schema": {"type": "object", "properties": {"ticker": {"type": "string"}},
                     "required": ["ticker"]},
}


async def snapshot(ticker: str) -> dict:
    return await asyncio.to_thread(market.snapshot, ticker)


async def market_summary(ticker: str, instructions: str = "") -> str:
    snap = await snapshot(ticker)
    user = f"Ticker: {snap['ticker']}\nDATA:\n{json.dumps(snap, indent=1)}"
    if instructions:
        user += f"\n\nExtra instructions from the room: {instructions}"
    body = await run_loop(SUMMARY_SYSTEM, [{"role": "user", "content": user}], [WEB_SEARCH])
    return f"{market.header_line(snap)}  \n_as of {snap['as_of_ny']}_\n\n{body}"


async def custom_task(instructions: str) -> str:
    async def handler(name, args):
        if name == "get_market_snapshot":
            return await snapshot(args["ticker"])
        raise ValueError(f"unknown tool {name}")
    return await run_loop(TASK_SYSTEM, [{"role": "user", "content": instructions}],
                          [WEB_SEARCH, SNAPSHOT_TOOL], handler)
