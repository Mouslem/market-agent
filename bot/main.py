"""Matrix market-summary agent: scheduled briefs + chat with tools."""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import os
import re
from collections import defaultdict, deque
from pathlib import Path
from zoneinfo import ZoneInfo

import markdown as md
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from nio import (AsyncClient, AsyncClientConfig, InviteMemberEvent, LoginResponse,
                 MatrixRoom, RoomMessageText)

from . import agent
from .store import Store

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"),
                    format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("market-agent")

HOMESERVER = os.environ["MATRIX_HOMESERVER"]
USER_ID = os.environ["MATRIX_USER_ID"]
PASSWORD = os.getenv("MATRIX_PASSWORD", "")
ADMINS = {u.strip() for u in os.getenv("ADMIN_USERS", "").split(",") if u.strip()}
TZ = ZoneInfo(os.getenv("TZ", "America/Toronto"))
DATA = Path(os.getenv("DATA_DIR", "/data"))
DATA.mkdir(parents=True, exist_ok=True)
HISTORY_TURNS = int(os.getenv("HISTORY_TURNS", "12"))

store = Store(DATA / "schedules.json")
scheduler = AsyncIOScheduler(timezone=TZ)
client = AsyncClient(HOMESERVER, USER_ID, config=AsyncClientConfig(encryption_enabled=False))
history: dict[str, deque] = defaultdict(lambda: deque(maxlen=HISTORY_TURNS * 2))
room_locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)


# ---------------------------------------------------------------- Matrix helpers
async def send(room_id: str, text: str, notice: bool = False):
    html = md.markdown(text, extensions=["nl2br", "sane_lists"])
    await client.room_send(room_id, "m.room.message", {
        "msgtype": "m.notice" if notice else "m.text",
        "body": text, "format": "org.matrix.custom.html", "formatted_body": html,
    })


async def typing(room_id: str, on: bool):
    try:
        await client.room_typing(room_id, on, timeout=60000)
    except Exception:
        pass


def is_admin(user: str) -> bool:
    return not ADMINS or user in ADMINS


# ---------------------------------------------------------------- scheduled jobs
async def run_schedule(sid: str):
    s = store.get(sid)
    if not s:
        return
    log.info("running schedule %s (%s)", sid, s["name"])
    await typing(s["room_id"], True)
    try:
        for t in s["tickers"]:
            await send(s["room_id"], await agent.market_summary(t, s["instructions"]))
        if not s["tickers"] and s["instructions"]:
            await send(s["room_id"], await agent.custom_task(s["instructions"]))
    except Exception as e:
        log.exception("schedule %s failed", sid)
        await send(s["room_id"], f"⚠️ Scheduled task **{s['name']}** failed: `{e}`", notice=True)
    finally:
        await typing(s["room_id"], False)


def register_job(s: dict):
    hh, mm = s["time"].split(":")
    trigger = CronTrigger(hour=int(hh), minute=int(mm), day_of_week=s["days"], timezone=TZ)
    scheduler.add_job(run_schedule, trigger, args=[s["id"]], id=s["id"],
                      replace_existing=True, misfire_grace_time=600, coalesce=True)


def next_run(sid: str) -> str | None:
    job = scheduler.get_job(sid)
    return job.next_run_time.strftime("%a %Y-%m-%d %H:%M %Z") if job and job.next_run_time else None


def describe(s: dict) -> dict:
    return {**s, "next_run": next_run(s["id"])}


# ---------------------------------------------------------------- chat tools
CHAT_TOOLS = [
    agent.WEB_SEARCH,
    agent.SNAPSHOT_TOOL,
    {"name": "post_summary_now",
     "description": "Generate and post the full market summary card for one or more tickers "
                    "into this room right now.",
     "input_schema": {"type": "object", "properties": {
         "tickers": {"type": "array", "items": {"type": "string"}},
         "instructions": {"type": "string"}}, "required": ["tickers"]}},
    {"name": "list_schedules", "description": "List this room's scheduled tasks with next run times.",
     "input_schema": {"type": "object", "properties": {}}},
    {"name": "add_schedule",
     "description": "Add a recurring task for this room. With tickers it posts a market summary "
                    "per ticker; with only instructions it runs that task (web research, "
                    "reminder, digest...) and posts the result.",
     "input_schema": {"type": "object", "properties": {
         "time": {"type": "string", "description": "HH:MM 24h, in the bot's timezone"},
         "days": {"type": "string", "description": "cron day_of_week: 'mon-fri' (default), "
                                                   "'*' every day, 'mon,wed,fri'..."},
         "tickers": {"type": "array", "items": {"type": "string"}},
         "instructions": {"type": "string"},
         "name": {"type": "string"}}, "required": ["time"]}},
    {"name": "update_schedule", "description": "Change fields of an existing schedule by id.",
     "input_schema": {"type": "object", "properties": {
         "id": {"type": "string"}, "time": {"type": "string"}, "days": {"type": "string"},
         "tickers": {"type": "array", "items": {"type": "string"}},
         "instructions": {"type": "string"}, "name": {"type": "string"}}, "required": ["id"]}},
    {"name": "remove_schedule", "description": "Delete a schedule by id.",
     "input_schema": {"type": "object", "properties": {"id": {"type": "string"}},
                      "required": ["id"]}},
    {"name": "run_schedule_now", "description": "Run an existing schedule immediately.",
     "input_schema": {"type": "object", "properties": {"id": {"type": "string"}},
                      "required": ["id"]}},
]
WRITE_TOOLS = {"add_schedule", "update_schedule", "remove_schedule"}


def make_handler(room_id: str, sender: str):
    async def handler(name: str, a: dict):
        if name in WRITE_TOOLS and not is_admin(sender):
            return {"error": f"{sender} is not allowed to change schedules (admins only)."}
        if name == "get_market_snapshot":
            return await agent.snapshot(a["ticker"])
        if name == "post_summary_now":
            for t in a["tickers"]:
                await send(room_id, await agent.market_summary(t, a.get("instructions", "")))
            return {"posted": a["tickers"]}
        if name == "list_schedules":
            return [describe(s) for s in store.list(room_id)]
        if name == "add_schedule":
            days = a.get("days") or "mon-fri"
            hh, mm = a["time"].split(":")
            CronTrigger(hour=int(hh), minute=int(mm), day_of_week=days)  # validates
            s = store.add(room_id, a["time"], days, a.get("tickers"), a.get("instructions", ""),
                          a.get("name", ""), sender)
            register_job(s)
            return describe(s)
        if name == "update_schedule":
            s = store.get(a["id"])
            if not s or s["room_id"] != room_id:
                return {"error": "no such schedule in this room"}
            s = store.update(a["id"], **{k: a.get(k) for k in
                                         ("time", "days", "tickers", "instructions", "name")})
            register_job(s)
            return describe(s)
        if name == "remove_schedule":
            s = store.get(a["id"])
            if not s or s["room_id"] != room_id:
                return {"error": "no such schedule in this room"}
            store.remove(a["id"])
            if scheduler.get_job(a["id"]):
                scheduler.remove_job(a["id"])
            return {"removed": a["id"]}
        if name == "run_schedule_now":
            s = store.get(a["id"])
            if not s or s["room_id"] != room_id:
                return {"error": "no such schedule in this room"}
            asyncio.create_task(run_schedule(a["id"]))
            return {"started": a["id"]}
        raise ValueError(f"unknown tool {name}")
    return handler


def chat_system(room: MatrixRoom, sender: str) -> str:
    now = dt.datetime.now(TZ).strftime("%A %Y-%m-%d %H:%M %Z")
    return f"""You are Market Agent, a bot in the Matrix room "{room.display_name}".
Current time: {now}. Your timezone for all schedules: {TZ.key}.
You post market briefs on a schedule and chat with the room's members about markets, news and
anything else. You can manage this room's scheduled tasks with your tools.
- When asked to add/change a schedule, do it with the tools, then confirm briefly with the id,
  time, days and next run. Default days for market summaries is mon-fri.
- "Send me X at 9am too" means add a NEW schedule; don't change the existing one.
- Before removing a schedule you're unsure about, list schedules and confirm with the user.
- Use get_market_snapshot for any numbers; never invent prices.
- Keep replies short and phone-friendly (Element X). Markdown is fine. Not financial advice.
The current message is from {sender} ({'admin' if is_admin(sender) else 'non-admin: may ask '
'questions and request summaries, but cannot change schedules'})."""


# ---------------------------------------------------------------- event handlers
def addressed_to_me(room: MatrixRoom, event: RoomMessageText) -> tuple[bool, str]:
    body = event.body.strip()
    if room.member_count <= 2:
        return True, body
    mentions = event.source.get("content", {}).get("m.mentions", {}).get("user_ids", [])
    localpart = USER_ID.split(":")[0].lstrip("@")
    display = room.user_name(USER_ID) or localpart
    hit = USER_ID in mentions or re.search(
        rf"(@?{re.escape(localpart)}|{re.escape(display)})\b", body, re.I)
    if hit or body.startswith("!"):
        body = re.sub(rf"^\s*(@?{re.escape(localpart)}(:\S+)?|{re.escape(display)})[:,]?\s*",
                      "", body, flags=re.I)
        return True, body
    return False, body


HELP = """**Market Agent** — mention me (or DM me) and ask in plain language, e.g.
- _what's VOO doing today?_
- _post the VOO summary now_
- _also send the VOO and QQQ summary at 16:15 on weekdays_
- _every Monday 08:30 give me the week's economic calendar_
- _list schedules_ / _remove schedule ab12cd_

Shortcuts: `!summary VOO QQQ`, `!schedules`, `!help`"""


async def on_message(room: MatrixRoom, event: RoomMessageText):
    if event.sender == USER_ID:
        return
    ok, text = addressed_to_me(room, event)
    if not ok or not text:
        return
    rid = room.room_id
    async with room_locks[rid]:
        await typing(rid, True)
        try:
            if text.startswith("!help"):
                return await send(rid, HELP)
            if text.startswith("!schedules"):
                items = [describe(s) for s in store.list(rid)]
                lines = [f"- `{s['id']}` **{s['name']}** — {s['time']} {s['days']} "
                         f"(next: {s['next_run']})" for s in items] or ["_No schedules yet._"]
                return await send(rid, "\n".join(lines))
            if text.startswith("!summary"):
                for t in text.split()[1:] or ["VOO"]:
                    await send(rid, await agent.market_summary(t))
                return

            who = room.user_name(event.sender) or event.sender
            msgs = list(history[rid]) + [{"role": "user", "content": f"[{who}] {text}"}]
            reply = await agent.run_loop(chat_system(room, event.sender), msgs, CHAT_TOOLS,
                                         make_handler(rid, event.sender))
            history[rid].append({"role": "user", "content": f"[{who}] {text}"})
            history[rid].append({"role": "assistant", "content": reply or "(done)"})
            if reply:
                await send(rid, reply)
        except Exception as e:
            log.exception("chat failed")
            await send(rid, f"⚠️ Sorry, something failed: `{e}`", notice=True)
        finally:
            await typing(rid, False)


async def on_invite(room: MatrixRoom, event: InviteMemberEvent):
    if event.state_key != USER_ID or event.membership != "invite":
        return
    if is_admin(event.sender):
        log.info("joining %s (invited by %s)", room.room_id, event.sender)
        await client.join(room.room_id)
        await send(room.room_id, HELP)
    else:
        log.warning("ignoring invite from non-admin %s", event.sender)


# ---------------------------------------------------------------- startup
async def login():
    cred = DATA / "credentials.json"
    if cred.exists():
        c = json.loads(cred.read_text())
        client.restore_login(c["user_id"], c["device_id"], c["access_token"])
        log.info("restored session for %s", c["user_id"])
        return
    resp = await client.login(PASSWORD, device_name="market-agent")
    if not isinstance(resp, LoginResponse):
        raise SystemExit(f"Matrix login failed: {resp}")
    cred.write_text(json.dumps({"user_id": resp.user_id, "device_id": resp.device_id,
                                "access_token": resp.access_token}))
    log.info("logged in as %s", resp.user_id)


def seed_default():
    room, tickers = os.getenv("DEFAULT_ROOM_ID"), os.getenv("DEFAULT_TICKERS", "VOO")
    if room and not store.list():
        store.add(room, os.getenv("DEFAULT_TIME", "12:00"), os.getenv("DEFAULT_DAYS", "mon-fri"),
                  tickers.split(","), "", "", "seed")


async def main():
    await login()
    # First sync without callbacks so we don't answer the old backlog.
    await client.sync(timeout=10000, full_state=True)
    for rid, room in list(client.invited_rooms.items()):
        if is_admin(room.inviter or ""):
            await client.join(rid)  # invites received while the bot was offline
    client.add_event_callback(on_message, RoomMessageText)
    client.add_event_callback(on_invite, InviteMemberEvent)

    seed_default()
    for s in store.list():
        register_job(s)
    scheduler.start()
    log.info("scheduler started with %d job(s)", len(store.list()))
    await client.sync_forever(timeout=30000, full_state=True)


if __name__ == "__main__":
    asyncio.run(main())
