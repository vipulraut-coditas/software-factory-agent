"""Append-only event log (run_dir/events.jsonl) that the dashboard reads. Never raises."""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path

_lock = threading.Lock()


def emit(run_dir, type_: str, **data) -> None:
    if not run_dir:
        return
    try:
        p = Path(run_dir)
        p.mkdir(parents=True, exist_ok=True)
        with _lock, (p / "events.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps({"ts": round(time.time(), 2), "type": type_, **data}, default=str) + "\n")
    except Exception:
        pass
