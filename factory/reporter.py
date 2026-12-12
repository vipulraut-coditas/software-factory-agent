"""Factory Floor reporter: pipeline stages, a 60s heartbeat, stage changes, done.

SAFETY: this module sends NOTHING unless ALL of these are set:
    FACTORY_FLOOR_ENABLED=1, FACTORY_FLOOR_URL=http://SERVER:8787, FACTORY_TOKEN=<team token>
Set FACTORY_FLOOR_DRY_RUN=1 to write the events to run_dir/floor-events.jsonl instead
of sending them (to inspect payloads safely). Reporting must never crash the factory:
every network error is swallowed and the heartbeat runs on its own daemon thread.
"""
from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

STATUSES = ("working", "blocked", "waiting_on_human", "done")


def _clip(s, n: int) -> str:
    return str(s or "")[:n]


class NullReporter:
    """Does nothing. The default."""
    enabled = False

    def __getattr__(self, name):
        return lambda *a, **k: None


class FloorReporter:
    enabled = True

    def __init__(self, url: str, token: str, stages: list[str], run_dir="", model: str = "",
                 dry_run: bool = False, interval: float = 60.0, send=None):
        u = url.rstrip("/")
        self.endpoint = u if u.endswith("/v1/events") else u + "/v1/events"
        self._token = token            # never logged, never written to disk
        self.stages = [_clip(s, 30) for s in stages][:20]
        self.run_dir = Path(run_dir) if run_dir else None
        self.model = model or "unknown"
        self.dry_run = dry_run
        self.interval = interval
        self._send_fn = send           # injectable for tests
        self.stage = self.stages[0]
        self.status = "working"
        self.now = "starting"
        self.message = ""
        self.progress = None
        self.tests = None
        self.interventions = 0
        self.agents = None   # set while several agents run at once
        self.links: dict = {}
        self._sent: list[float] = []   # timestamps, for the 30/min limit
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None
        self._done = False

    # ---- public API -------------------------------------------------
    def start(self) -> None:
        self._post({"type": "pipeline", "stages": self.stages, "stage": self.stage})
        self.heartbeat()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def set_stage(self, stage: str, now: str = "", status: str = "working") -> None:
        if stage in self.stages:
            self.stage = stage
        self.status, self.now = status, _clip(now or f"Running {stage}", 200)
        self._post({"type": "stage_change", "stage": self.stage})
        self.heartbeat()

    def update(self, **kw) -> None:
        """now=, message=, progress=(done,total), tests=(passed,failed), status=, link=(name,url)"""
        if "now" in kw:
            self.now = _clip(kw["now"], 200)
        if "message" in kw:
            self.message = _clip(kw["message"], 500)
        if kw.get("progress"):
            self.progress = {"done": int(kw["progress"][0]), "total": int(kw["progress"][1])}
        if kw.get("tests"):
            self.tests = {"passed": int(kw["tests"][0]), "failed": int(kw["tests"][1])}
        if kw.get("status") in STATUSES:
            self.status = kw["status"]
        if "agents" in kw:
            self.agents = int(kw["agents"])
        if kw.get("link"):
            self.links[kw["link"][0]] = kw["link"][1]

    def human_intervention(self, note: str = "") -> None:
        """Call ONLY when a human really did something. The count is shown to judges."""
        self.interventions += 1
        self._post({"type": "human_intervention", "message": _clip(note, 200)})
        self.heartbeat()

    def artifact(self, name: str, url: str) -> None:
        self._post({"type": "artifact", "name": _clip(name, 60), "url": _clip(url, 300)})

    def heartbeat(self) -> None:
        self._post(self._heartbeat_body())

    def done(self, message: str = "") -> None:
        self._done = True
        self.status = "done"
        self._stop.set()
        self._post({"type": "done", "message": _clip(message, 500), "links": self._links()})

    # ---- internals --------------------------------------------------
    def _links(self) -> dict:
        return dict(list(self.links.items())[:5])

    def _usage(self) -> dict:
        calls, tin, tout = 0, 0, 0
        p = self.run_dir / "usage.jsonl" if self.run_dir else None
        if p and p.is_file():
            for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                calls += 1
                tin += int(r.get("tokens_in", 0))
                tout += int(r.get("tokens_out", 0))
        # local/open models: send tokens, omit cost_usd
        return {"llm_calls": calls,
                "by_model": [{"model": _clip(self.model, 100), "input_tokens": tin, "output_tokens": tout}]}

    def _heartbeat_body(self) -> dict:
        b = {"type": "heartbeat", "stage": self.stage, "status": self.status, "now": self.now,
             "agents_active": (max(self.agents, 1) if self.agents is not None else 1) if self.status == "working" else 0,
             "human_interventions": self.interventions, "usage": self._usage()}
        if self.message:
            b["message"] = self.message
        if self.progress:
            b["progress"] = self.progress
        if self.tests:
            b["tests"] = self.tests
        if self.links:
            b["links"] = self._links()
        return b

    def _loop(self) -> None:
        while not self._stop.wait(self.interval):
            self.heartbeat()

    def _post(self, body: dict) -> None:
        try:
            with self._lock:
                data = json.dumps(body)
                if len(data.encode("utf-8")) > 32 * 1024:
                    return
                if self.dry_run:
                    self._record(body)
                    return
                now = time.time()
                self._sent = [t for t in self._sent if now - t < 60]
                if len(self._sent) >= 28 and body.get("type") == "heartbeat":
                    return  # stay under 30 msgs/min; the next heartbeat covers it
                self._sent.append(now)
                if self._send_fn:
                    self._send_fn(self.endpoint, body)
                    return
                req = urllib.request.Request(
                    self.endpoint, data=data.encode("utf-8"), method="POST",
                    headers={"Content-Type": "application/json", "Authorization": f"Bearer {self._token}",
                             "User-Agent": "software-factory-agent/1.0"})
                try:
                    urllib.request.urlopen(req, timeout=5).read()
                except urllib.error.HTTPError as e:
                    self._record({"http_error": e.code, "body": body.get("type")})
        except Exception as e:  # never crash the factory because of a report
            self._record({"report_error": type(e).__name__})

    def _record(self, obj) -> None:
        if not self.run_dir:
            return
        try:
            self.run_dir.mkdir(parents=True, exist_ok=True)
            with (self.run_dir / "floor-events.jsonl").open("a", encoding="utf-8") as f:
                f.write(json.dumps({"ts": round(time.time(), 1), **obj}) + "\n")
        except OSError:
            pass


def reporter_from_env(stages: list[str], run_dir="", model: str = ""):
    """Returns a NullReporter unless explicitly enabled. Never raises."""
    if os.getenv("FACTORY_FLOOR_ENABLED", "") != "1":
        return NullReporter()
    url, token = os.getenv("FACTORY_FLOOR_URL", ""), os.getenv("FACTORY_TOKEN", "")
    dry = os.getenv("FACTORY_FLOOR_DRY_RUN", "") == "1"
    if not dry and not (url and token):
        return NullReporter()
    return FloorReporter(url or "http://dry-run.invalid", token, stages, run_dir, model, dry_run=dry)
