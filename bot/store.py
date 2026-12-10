"""Persistent schedule store (a small JSON file in the data volume)."""
from __future__ import annotations

import json
import os
import re
import threading
import uuid
from pathlib import Path

TIME_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")


class Store:
    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.Lock()
        self.data = {"schedules": []}
        if path.exists():
            self.data = json.loads(path.read_text())

    def _save(self):
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=2))
        os.replace(tmp, self.path)

    def list(self, room_id: str | None = None) -> list[dict]:
        s = self.data["schedules"]
        return [x for x in s if room_id is None or x["room_id"] == room_id]

    def get(self, sid: str) -> dict | None:
        return next((x for x in self.data["schedules"] if x["id"] == sid), None)

    def add(self, room_id: str, time: str, days: str = "mon-fri", tickers=None,
            instructions: str = "", name: str = "", created_by: str = "") -> dict:
        if not TIME_RE.match(time):
            raise ValueError("time must be HH:MM (24h)")
        tickers = [t.upper().strip() for t in (tickers or []) if t.strip()]
        if not tickers and not instructions:
            raise ValueError("a schedule needs tickers, instructions, or both")
        item = {
            "id": uuid.uuid4().hex[:6], "room_id": room_id, "time": time, "days": days,
            "tickers": tickers, "instructions": instructions,
            "name": name or (", ".join(tickers) + " summary" if tickers else "custom task"),
            "created_by": created_by,
        }
        with self._lock:
            self.data["schedules"].append(item)
            self._save()
        return item

    def update(self, sid: str, **fields) -> dict:
        with self._lock:
            item = self.get(sid)
            if not item:
                raise KeyError(f"no schedule {sid}")
            if "time" in fields and fields["time"] is not None and not TIME_RE.match(fields["time"]):
                raise ValueError("time must be HH:MM (24h)")
            if fields.get("tickers") is not None:
                fields["tickers"] = [t.upper().strip() for t in fields["tickers"] if t.strip()]
            for k, v in fields.items():
                if v is not None and k in ("time", "days", "tickers", "instructions", "name"):
                    item[k] = v
            self._save()
            return item

    def remove(self, sid: str) -> bool:
        with self._lock:
            before = len(self.data["schedules"])
            self.data["schedules"] = [x for x in self.data["schedules"] if x["id"] != sid]
            self._save()
            return len(self.data["schedules"]) < before
