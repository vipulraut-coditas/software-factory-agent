"""Local dashboard: a Jira-style board of the factory's tasks plus a pipeline overview of its agents.
Read-only. It only reads run folders (events.jsonl, plan.json, round_N/report.json, usage.jsonl).

    python -m factory.dashboard --runs-dir ~/.factory/runs --port 8765
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

AGENTS = [
    {"stage": "plan", "name": "Planner", "role": "Turns the request into acceptance criteria and tasks", "prefix": ("planner.",)},
    {"stage": "baseline", "name": "QA · Baseline", "role": "Runs the existing tests so nothing can silently break", "prefix": ()},
    {"stage": "write_tests", "name": "QA · Test writer", "role": "Writes tests for every criterion before any code exists", "prefix": ("qa.write_tests",)},
    {"stage": "code", "name": "Coder", "role": "Implements one task at a time; may not edit tests", "prefix": ("coder.",)},
    {"stage": "verify", "name": "QA · Gate + Reviewer", "role": "Plain-code gate plus an independent model review", "prefix": ("qa.review",)},
    {"stage": "ship", "name": "Shipper · 2nd check", "role": "Fresh-clone re-test, then commit and push", "prefix": ()},
]
COLUMNS = ["todo", "in_progress", "in_review", "rework", "done", "blocked"]


def _jsonl(p: Path) -> list[dict]:
    out = []
    try:
        for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                out.append(json.loads(line))
            except ValueError:
                pass
    except OSError:
        pass
    return out


def _json(p: Path):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def find_runs(root: Path) -> list[Path]:
    runs = [p.parent for p in root.rglob("events.jsonl") if "work" not in p.relative_to(root).parts
            and ".git" not in p.relative_to(root).parts and "node_modules" not in p.relative_to(root).parts]
    return sorted(runs, key=lambda p: (p / "events.jsonl").stat().st_mtime, reverse=True)


def build_view(run: Path, root: Path) -> dict:
    events = _jsonl(run / "events.jsonl")
    plan = _json(run / "plan.json") or {}
    usage = _jsonl(run / "usage.jsonl")
    now = time.time()
    start = events[0]["ts"] if events else now
    run_end = next((e for e in reversed(events) if e["type"] == "run_end"), None)
    ship_end = next((e for e in reversed(events) if e["type"] == "stage_end" and e.get("stage") == "ship"), None)
    finished = bool(run_end)
    end = (ship_end or run_end or {}).get("ts") if finished else None

    # ---- agents / stages
    agents = []
    for a in AGENTS:
        st = {"status": "pending", "runs": 0, "seconds": 0.0, "detail": "", "started": None}
        for e in events:
            if e.get("stage") != a["stage"]:
                continue
            if e["type"] == "stage_start":
                st.update(status="running", started=e["ts"], detail=e.get("now", ""))
                st["runs"] += 1
            elif e["type"] == "stage_end":
                st["seconds"] += e["ts"] - (st["started"] or e["ts"])
                st.update(status=e.get("status", "done"), started=None, detail=e.get("detail") or st["detail"])
        if st["status"] == "running" and st["started"]:
            st["seconds"] += now - st["started"]
        mine = [u for u in usage if u["agent"].startswith(a["prefix"])] if a["prefix"] else []
        agents.append({**{k: a[k] for k in ("stage", "name", "role")}, **st, "seconds": round(st["seconds"], 1),
                       "calls": len(mine), "tokens": sum(u.get("tokens", 0) for u in mine)})

    # ---- tasks (the Jira board)
    tasks = {t["id"]: {**t, "state": "todo", "files_changed": [], "note": "", "history": []} for t in plan.get("tasks", [])}
    crit_text = {c["id"]: c["text"] for c in plan.get("criteria", [])}

    def move(tid, state, why=""):
        if tid in tasks and tasks[tid]["state"] != state:
            tasks[tid]["state"] = state
            tasks[tid]["history"].append({"state": state, "why": why})

    for e in events:
        t = e["type"]
        if t == "task_start":
            if e["task"] == "FIX":
                for k, v in tasks.items():
                    if v["state"] == "rework":
                        move(k, "in_progress", "fixing QA findings")
            else:
                move(e["task"], "in_progress", f"round {e.get('round', 0)}")
        elif t == "task_end":
            if e["task"] == "FIX":
                for k, v in tasks.items():
                    if v["state"] == "in_progress":
                        move(k, "in_review", "fix applied")
            elif e.get("ok"):
                move(e["task"], "in_review", "coded; awaiting QA")
                if e["task"] in tasks:
                    tasks[e["task"]]["files_changed"] = e.get("files", [])
                    tasks[e["task"]]["note"] = e.get("detail", "")
            else:
                move(e["task"], "rework", e.get("detail", "coder failed"))
        elif t == "task_qa_start":
            move(e["task"], "in_review", "QA agent reviewing this task")
        elif t == "task_qa_end":
            if e["task"] in tasks:
                tasks[e["task"]]["note"] = ("QA review: " + (e.get("detail") or "no blocking findings"))[:200]
        elif t == "round_result":
            rep = _json(run / f"round_{e['round']}" / "report.json") or {}
            cs = rep.get("criteria", {})
            for k, v in tasks.items():
                if v["state"] != "in_review":
                    continue
                need = v.get("criteria", [])
                ok = all(cs.get(c, {}).get("status") == "pass" for c in need) if need else e["verdict"] == "PASS"
                if e["verdict"] == "PASS" or ok:
                    move(k, "done", f"round {e['round']}: criteria pass")
                else:
                    move(k, "rework", f"round {e['round']}: " + ", ".join(c for c in need if cs.get(c, {}).get("status") != "pass"))
    if run_end and run_end.get("verdict") in ("BLOCKED", "STOP"):
        for k, v in tasks.items():
            if v["state"] in ("todo", "in_progress", "rework"):
                move(k, "blocked", run_end.get("message", "")[:120])

    # ---- criteria / tests from the latest report
    reports = sorted(run.glob("round_*/report.json"), key=lambda p: int(p.parent.name.split("_")[1]))
    last = _json(reports[-1]) if reports else {}
    crit = [{"id": c["id"], "text": c["text"], **((last or {}).get("criteria", {}).get(c["id"], {"status": "pending", "tests": []}))}
            for c in plan.get("criteria", [])]
    tests = (last or {}).get("tests", {"passed": 0, "total": 0})
    rounds = [{"round": r["round"], "verdict": r["verdict"], "problems": r.get("problems", []),
               "passed": r["tests"]["passed"], "total": r["tests"]["total"]} for r in (_json(p) for p in reports) if r]

    verdict = (run_end or {}).get("verdict") or ""
    ship = _json(run / "ship.json")
    status = "running" if not run_end else {"PASS": "passed"}.get(verdict, verdict.lower() or "finished")
    if run_end and verdict == "PASS" and ship is None and any(e.get("stage") == "ship" for e in events):
        status = "shipping"
    req = next((e for e in events if e["type"] == "run_start"), {})
    feed = []
    for e in events[-120:]:
        txt = {"run_start": lambda: f"Run started on {e.get('model')}",
               "stage_start": lambda: f"▶ {e.get('stage')}: {e.get('now', '')}",
               "stage_end": lambda: f"■ {e.get('stage')} → {e.get('status')}" + (f" ({e.get('detail')})" if e.get("detail") else ""),
               "task_start": lambda: f"Task {e.get('task')} started",
               "task_end": lambda: f"Task {e.get('task')} {'coded' if e.get('ok') else 'FAILED'}: {e.get('detail', '')}",
               "task_qa_start": lambda: f"QA agent reviewing task {e.get('task')}",
               "task_qa_end": lambda: f"QA review of task {e.get('task')}: {e.get('findings', 0)} findings" + (f", {e.get('blocking')} blocking (fixing now)" if e.get("blocking") else ""),
               "round_result": lambda: f"Round {e.get('round')}: {e.get('verdict')} — {e.get('passed')}/{e.get('total')} tests pass, {e.get('problems')} problems",
               "run_end": lambda: f"Run finished: {e.get('verdict')} {e.get('message', '')}"}.get(e["type"], lambda: e["type"])()
        feed.append({"ts": e["ts"], "type": e["type"], "text": txt})
    ut = sum(u.get("tokens", 0) for u in usage)
    return {"id": str(run.relative_to(root)).replace("\\", "/"), "status": status, "verdict": verdict,
            "request": req.get("request", ""), "model": req.get("model", ""), "started": start,
            "elapsed": round((end or now) - start, 1), "agents": agents,
            "columns": COLUMNS, "tasks": list(tasks.values()), "criteria": crit, "tests": tests, "rounds": rounds,
            "assumptions": list(dict.fromkeys((plan.get("assumptions") or []))),
            "calls": len(usage), "tokens": ut, "feed": list(reversed(feed)), "ship": ship,
            "crit_text": crit_text, "has_patch": (run / "final.patch").exists()}


_GH = re.compile(r"^(https://github\.com/[\w.-]+/[\w.-]+(\.git)?/?|git@github\.com:[\w.-]+/[\w.-]+(\.git)?|[\w.-]+/[\w.-]+)$")


def _pid_alive(pid: int) -> bool:
    try:
        if os.name == "nt":
            out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True, timeout=10).stdout
            return str(pid) in out
        os.kill(pid, 0)
        return True
    except Exception:
        return False


class _Adopted:
    """Stand-in for a run started before this dashboard (re)started."""
    def __init__(self, pid: int):
        self.pid = pid

    def poll(self):
        return None if _pid_alive(self.pid) else 0


class Launcher:
    """Starts `factory.autopilot` as a child process. Secrets (GITHUB_TOKEN, model key) come from this
    process's environment, never from the browser form."""
    proc = None
    workdir: Path | None = None
    started = 0.0

    @classmethod
    def start(cls, root: Path, repo_url: str, problem: str, push: bool) -> dict:
        repo_url, problem = repo_url.strip(), problem.strip()
        if not repo_url and not problem:
            return {"error": "Give a GitHub link or a problem statement (at least one is required)."}
        if repo_url and not _GH.match(repo_url):
            return {"error": "That does not look like a GitHub repo link (https://github.com/owner/repo, git@github.com:owner/repo or owner/repo)."}
        if len(problem) > 60000:
            return {"error": "Problem statement is too long (max 60,000 characters)."}
        if cls.proc and cls.proc.poll() is None:
            return {"error": "A run is in progress. Use the Change request box to add work to it."}
        wd = root / "auto" / time.strftime("%Y%m%d-%H%M%S")
        wd.mkdir(parents=True, exist_ok=True)
        cmd = [sys.executable, "-m", "factory.autopilot", "--workdir", str(wd), "--watch"]
        if repo_url:
            cmd += ["--repo-url", repo_url]
        if problem:
            (wd / "problem.md").write_text(problem, encoding="utf-8")
            cmd += ["--problem", "@" + str(wd / "problem.md")]
        if not (push and repo_url):
            cmd.append("--no-push")
        log = open(wd / "factory.log", "wb")
        cls.proc = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT, env=os.environ.copy(), cwd=str(Path(__file__).resolve().parent.parent))
        cls.workdir, cls.started = wd, time.time()
        (wd / "pid").write_text(str(cls.proc.pid), encoding="utf-8")
        return {"ok": True, "prefix": str(wd.relative_to(root)).replace("\\", "/") + "/"}

    @classmethod
    def recover(cls, root: Path) -> None:
        """After a dashboard restart: re-attach to a run that is still alive, so it is not forgotten
        (and a second run is not started on top of it)."""
        base = root / "auto"
        if cls.proc or not base.is_dir():
            return
        for d in sorted((x for x in base.iterdir() if x.is_dir()), reverse=True)[:5]:
            try:
                pid = int((d / "pid").read_text().strip())
            except (OSError, ValueError):
                continue
            if _pid_alive(pid):
                cls.proc, cls.workdir, cls.started = _Adopted(pid), d, (d / "pid").stat().st_mtime
                return

    @classmethod
    def finish(cls) -> dict:
        """Ask the running factory to stop after its current job; it then sends 'done'."""
        if not (cls.proc and cls.proc.poll() is None and cls.workdir):
            return {"error": "No factory run is active."}
        (cls.workdir / "STOP").write_text("finish", encoding="utf-8")
        return {"ok": True}

    @classmethod
    def queue(cls, root: Path, text: str) -> dict:
        """Add a change request to the active run; the autopilot picks it up from <workdir>/inbox."""
        text = text.strip()
        if not text:
            return {"error": "Describe the change you want."}
        if len(text) > 60000:
            return {"error": "Change request is too long (max 60,000 characters)."}
        if not (cls.proc and cls.proc.poll() is None and cls.workdir):
            return {"error": "No factory run is active. Start a run first."}
        box = cls.workdir / "inbox"
        box.mkdir(exist_ok=True)
        n = len(list(box.iterdir())) + 1
        (box / f"{time.strftime('%H%M%S')}-{n:03d}.md").write_text(text, encoding="utf-8")
        return {"ok": True, "queued": True}

    @classmethod
    def status(cls, root: Path) -> dict:
        if not cls.workdir:
            return {"state": "idle"}
        rc = cls.proc.poll() if cls.proc else None
        try:
            tail = (cls.workdir / "factory.log").read_text(encoding="utf-8", errors="replace")[-1500:]
        except OSError:
            tail = ""
        for k in os.environ:       # belt and braces: never echo a secret back to the page
            if k.endswith(("TOKEN", "API_KEY")) and os.environ[k]:
                tail = tail.replace(os.environ[k], "***")
        box = cls.workdir / "inbox"
        queued = len(list(box.glob("*.md"))) if box.is_dir() else 0
        accepted = len(list(box.glob("*.done"))) if box.is_dir() else 0
        return {"queued": queued, "accepted": accepted,
                "state": "running" if rc is None else ("finished" if rc == 0 else "failed"), "returncode": rc,
                "prefix": str(cls.workdir.relative_to(root)).replace("\\", "/") + "/", "log": tail,
                "seconds": round(time.time() - cls.started)}


class Handler(BaseHTTPRequestHandler):
    root: Path = Path(".")

    def log_message(self, *a):
        pass

    def _send(self, code, body: bytes, ctype="application/json"):
        self.send_response(code)
        self.send_header("Content-Type", ctype + "; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        path = urlparse(self.path).path
        host = self.headers.get("Host", "")
        origin = self.headers.get("Origin", "")
        # only our own page may start runs (blocks other websites from posting to localhost)
        if path not in ("/api/start", "/api/request", "/api/finish") or origin not in (f"http://{host}",) or not self.headers.get("Content-Type", "").startswith("application/json"):
            return self._send(403, b'{"error":"forbidden"}')
        try:
            n = int(self.headers.get("Content-Length", "0"))
            data = json.loads(self.rfile.read(min(n, 200000)) or b"{}")
            if path == "/api/finish":
                res = Launcher.finish()
            elif path == "/api/request":
                res = Launcher.queue(self.root.resolve(), str(data.get("text", "")))
            else:
                res = Launcher.start(self.root.resolve(), str(data.get("repo_url", "")), str(data.get("problem", "")), bool(data.get("push")))
            return self._send(400 if "error" in res else 200, json.dumps(res).encode())
        except Exception as e:
            return self._send(500, json.dumps({"error": f"{type(e).__name__}: {e}"}).encode())

    def do_GET(self):
        path = unquote(urlparse(self.path).path)
        try:
            if path == "/":
                return self._send(200, HTML.encode("utf-8"), "text/html")
            if path == "/api/launch":
                return self._send(200, json.dumps(Launcher.status(self.root.resolve())).encode())
            if path == "/api/runs":
                return self._send(200, json.dumps([str(r.relative_to(self.root)).replace("\\", "/") for r in find_runs(self.root)]).encode())
            if path.startswith("/api/run/"):
                rel = path[len("/api/run/"):]
                run = (self.root / rel).resolve()
                if self.root.resolve() not in run.parents or not (run / "events.jsonl").exists():
                    return self._send(404, b'{"error":"not found"}')
                return self._send(200, json.dumps(build_view(run, self.root.resolve())).encode())
            if path.startswith("/api/patch/"):
                run = (self.root / path[len("/api/patch/"):]).resolve()
                f = run / "final.patch"
                if self.root.resolve() in run.parents and f.exists():
                    return self._send(200, f.read_bytes(), "text/plain")
            return self._send(404, b'{"error":"not found"}')
        except Exception as e:
            return self._send(500, json.dumps({"error": f"{type(e).__name__}: {e}"}).encode())


def _idle_heartbeat(interval: float = 60.0) -> None:
    """Keep the Factory Floor tile alive (no 'stalled') while no run is active.
    While a run is active its own reporter sends the heartbeats; this stays quiet then.
    Does nothing unless Factory Floor reporting is explicitly enabled."""
    import threading
    from .graph import STAGES
    from .reporter import NullReporter, reporter_from_env
    rep = reporter_from_env(STAGES, "", os.getenv("FACTORY_MODEL", ""))
    if isinstance(rep, NullReporter):
        return
    rep.now = "Factory online, waiting for a problem statement"

    def busy() -> bool:
        p = Launcher.proc
        return p is not None and p.poll() is None

    def loop():
        sent_pipeline = False
        while True:
            try:
                if not busy():
                    if not sent_pipeline:
                        rep._post({"type": "pipeline", "stages": rep.stages, "stage": rep.stage})
                        sent_pipeline = True
                    rep.heartbeat()
            except Exception:
                pass
            time.sleep(interval)
    threading.Thread(target=loop, daemon=True).start()


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog="factory-dashboard")
    ap.add_argument("--runs-dir", default=str(Path.home() / ".factory"))
    ap.add_argument("--port", type=int, default=8765)
    a = ap.parse_args(argv)
    Handler.root = Path(a.runs_dir).resolve()
    srv = ThreadingHTTPServer(("127.0.0.1", a.port), Handler)   # localhost only
    print(f"Factory dashboard: http://127.0.0.1:{a.port}  (runs under {Handler.root})")
    Launcher.recover(Handler.root)
    _idle_heartbeat()
    srv.serve_forever()


HTML = r"""<!doctype html><html><head><meta charset="utf-8"><title>Factory board</title>
<link rel="preconnect" href="https://fonts.googleapis.com"><link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600&family=Urbanist:wght@600;700;800&display=swap" rel="stylesheet">
<style>
:root{--bg:#f5f5f5;--card:#fff;--ink:#171717;--mut:#736A85;--line:#EBE9EF;--violet:#9900E6;--turq:#11CAE6;--red:#FF174F;--purple:#5B0FFE;--green:#16a34a;--amber:#f59e0b;
--grad:linear-gradient(135deg,#9900E6,#11CAE6);--hf:'Urbanist',system-ui,sans-serif;--bf:'Inter',system-ui,sans-serif}
*{box-sizing:border-box}body{margin:0;font:400 14px/1.5 var(--bf);background:var(--bg);color:var(--ink)}
header{background:var(--grad);color:#fff;padding:14px 24px;display:flex;gap:16px;align-items:center}
header h1{font:800 22px/1.2 var(--hf);margin:0;letter-spacing:-.2px}select{padding:6px 10px;border-radius:8px;border:0;max-width:340px;font:500 13px var(--bf)}
.pill{padding:3px 12px;border-radius:999px;font:600 11px var(--bf);text-transform:uppercase;letter-spacing:.04em;background:#fff;color:var(--ink);display:inline-block}
.s-running,.s-shipping{background:#f3e5fb;color:var(--violet)}.s-passed,.s-done{background:#dcfce7;color:#15803d}.s-blocked,.s-stop,.s-error,.s-stopped,.s-fail{background:#ffe4ea;color:#c9103a}.s-rework{background:#fef3c7;color:#92600a}.s-pending{background:var(--line);color:var(--mut)}
main{padding:8px 24px 32px;max-width:1500px;margin:auto}h2{font:700 13px var(--hf);text-transform:uppercase;letter-spacing:.08em;color:var(--mut);margin:24px 0 10px}
.kpis{display:flex;gap:12px;flex-wrap:wrap}.kpi{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:12px 18px;min-width:128px;box-shadow:0 1px 3px rgba(0,0,0,.06)}.kpi b{display:block;font:800 26px/1.2 var(--hf)}.kpi span{color:var(--mut);font-size:12px}
.req{background:var(--card);border:1px solid var(--line);border-left:4px solid var(--violet);padding:12px 16px;border-radius:12px;white-space:pre-wrap}
.flow{display:flex;gap:8px;align-items:stretch;overflow-x:auto;padding-bottom:6px}.arrow{align-self:center;color:var(--turq);font-size:22px}
.agent{background:var(--card);border:1px solid var(--line);border-top:4px solid var(--line);border-radius:12px;padding:14px;min-width:190px;flex:1;box-shadow:0 1px 3px rgba(0,0,0,.06)}
.agent.running{border-top-color:var(--violet);animation:pulse 1.4s infinite}.agent.done{border-top-color:var(--green)}.agent.rework{border-top-color:var(--amber)}.agent.blocked,.agent.error,.agent.stopped{border-top-color:var(--red)}
@keyframes pulse{50%{box-shadow:0 0 0 5px #f3e5fb}}.agent h3{margin:0 0 2px;font:700 16px var(--hf)}.agent p{margin:2px 0 10px;color:var(--mut);font-size:12px}.agent small{display:block;color:var(--mut);margin-top:3px}
.board{display:grid;grid-template-columns:repeat(6,minmax(170px,1fr));gap:12px}.col{background:#ebe9ef80;border:1px solid var(--line);border-radius:12px;padding:10px;min-height:120px}
.col h4{margin:0 0 10px;font:700 12px var(--hf);color:var(--mut);text-transform:uppercase;letter-spacing:.06em}.col h4 em{font-style:normal;background:var(--line);border-radius:999px;padding:1px 8px;margin-left:4px}
.ticket{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:10px 12px;margin-bottom:10px;box-shadow:0 1px 3px rgba(0,0,0,.06)}.ticket .k{color:var(--violet);font-size:12px;font-weight:600}.ticket b{font-family:var(--hf);font-size:15px}
.chip{display:inline-block;font-size:11px;border-radius:999px;padding:1px 8px;margin:3px 3px 0 0;background:var(--line)}.chip.pass{background:#dcfce7;color:#15803d}.chip.fail,.chip.no_test{background:#ffe4ea;color:#c9103a}
.ticket small{display:block;color:var(--mut);margin-top:3px;font-size:11px;word-break:break-all}
table{border-collapse:collapse;width:100%;background:var(--card);border:1px solid var(--line);border-radius:12px;overflow:hidden}td,th{padding:8px 12px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top}th{font:600 12px var(--bf);color:var(--mut);background:#fafafa}
.two{display:grid;grid-template-columns:3fr 2fr;gap:16px}.feed{background:var(--card);border:1px solid var(--line);border-radius:12px;max-height:340px;overflow:auto}.feed div{padding:6px 12px;border-bottom:1px solid var(--line);font-size:13px}.feed time{color:var(--mut);margin-right:8px;font-size:11px}
ul{margin:4px 0;padding-left:18px}a{color:var(--violet)}
#start{max-width:1500px;margin:20px auto 0;padding:0 24px}.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:20px 24px;box-shadow:0 1px 3px rgba(0,0,0,.06)}
.card h2{font:700 24px var(--hf);text-transform:none;letter-spacing:0;color:var(--ink);margin:0 0 4px}
.card label{display:block;font-weight:600;margin:14px 0}.card label small{font-weight:400;color:var(--mut)}
#repo,#prob{display:block;width:100%;margin-top:6px;padding:10px 12px;border:1px solid #d6d1de;border-radius:8px;font:400 14px var(--bf);color:var(--ink)}
#repo:focus,#prob:focus{outline:2px solid var(--violet);border-color:var(--violet)}
.card .chk{font-weight:400}.chk input{margin-right:6px;accent-color:var(--violet)}.row{display:flex;gap:14px;align-items:center}
#go,#crgo{background:var(--grad);color:#fff;border:0;border-radius:8px;padding:14px 32px;font:600 16px/1 var(--bf);cursor:pointer}#go:hover,#crgo:hover{opacity:.92}#go:disabled{opacity:.5;cursor:default}
#msg,#crmsg{color:var(--red);font-weight:500}#cr{max-width:1200px;margin:16px auto 0;padding:0 24px}#crt{width:100%}.hint{color:var(--mut);font-size:12px;margin:10px 0 0}#launch{margin-top:10px}#launch pre{background:#171717;color:#EBE9EF;padding:10px;border-radius:8px;max-height:160px;overflow:auto;font-size:12px;white-space:pre-wrap}
.toggle{background:#fff;color:var(--violet);border:0;border-radius:8px;padding:7px 16px;cursor:pointer;font:600 13px var(--bf)}
</style></head><body>
<header><h1>🏭 Software Factory board</h1><select id="runs"></select><button class="toggle" id="newrun" type="button">＋ New run</button><span id="status" class="pill"></span><span id="upd" style="margin-left:auto;font-size:12px;opacity:.8"></span></header>
<section id="start"><form id="f" class="card">
 <h2>Start the factory</h2>
 <label>GitHub repository link <small>(optional if you give a problem statement)</small>
  <input id="repo" placeholder="https://github.com/owner/repo" autocomplete="off"></label>
 <label>Problem statement <small>(optional if you give a GitHub link: then the factory works on the repo's open issues)</small>
  <textarea id="prob" rows="5" placeholder="Describe what to build or change. With no GitHub link, a new project is created from this text."></textarea></label>
 <label class="chk"><input type="checkbox" id="push"> Push the result to the repo's main branch (leave off for a rehearsal; needs GITHUB_TOKEN)</label>
 <div class="row"><button id="go" type="submit">▶ Start factory</button><span id="msg"></span></div>
 <p class="hint">At least one of the two is required. Keys and tokens are read from the environment the dashboard was started in, never from this page.</p>
 <div id="launch"></div></form></section>
<section id="cr" style="display:none"><form id="crf" class="card">
 <h2>Change request <small>(sent to the running factory)</small></h2>
 <textarea id="crt" rows="3" placeholder="Describe a new requirement or change. The factory builds it right after the current job."></textarea>
 <div class="row"><button id="crgo" type="submit">＋ Send change request</button><button id="crfin" type="button" class="toggle">■ Finish (send done)</button><span id="crmsg"></span> <span id="crcount" class="hint"></span></div>
</form></section>
<main id="app"><p>Waiting for a run… start one with <code>python -m factory.demo</code> or <code>factory-auto</code>.</p></main>
<script>
let cur=null,waitPrefix=null;const $=s=>document.querySelector(s);
const esc=s=>String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const fmt=s=>s<90?Math.round(s)+'s':Math.floor(s/60)+'m '+Math.round(s%60)+'s';
const LABEL={todo:'To Do',in_progress:'In Progress',in_review:'In QA Review',rework:'Rework',done:'Done',blocked:'Blocked'};
async function loadRuns(){const r=await (await fetch('/api/runs')).json();const sel=$('#runs');
 if(JSON.stringify(r)!==sel.dataset.l){sel.dataset.l=JSON.stringify(r);sel.innerHTML=r.map(x=>`<option>${esc(x)}</option>`).join('');if(cur&&r.includes(cur))sel.value=cur}
 if(waitPrefix){const m=r.find(x=>x.startsWith(waitPrefix));if(m){cur=m;sel.value=cur;waitPrefix=null}}
 if(!cur&&r.length&&!waitPrefix){let a=null;try{const l=await (await fetch('/api/launch')).json();if(l.state==='running')a=r.find(x=>x.startsWith(l.prefix))}catch(e){}
  cur=a||r[0];sel.value=cur}}
$('#runs').onchange=e=>{cur=e.target.value;tick()};
async function launch(){try{const l=await (await fetch('/api/launch')).json();const el=$('#launch');
 if(l.state==='idle'){el.innerHTML='';return}
 const c={running:'s-running',finished:'s-done',failed:'s-fail'}[l.state];
 el.innerHTML=`<span class="pill ${c}">${l.state}</span> ${l.state==='running'?'factory is working ('+l.seconds+'s) - the board below follows it':''}${l.state==='failed'?'<pre>'+esc(l.log)+'</pre>':''}`;
 $('#go').disabled=l.state==='running';
 $('#cr').style.display=l.state==='running'?'':'none';$('#crcount').textContent='queued: '+(l.queued||0)+' · accepted: '+(l.accepted||0)}catch(e){}}
$('#crfin').onclick=async()=>{const r=await fetch('/api/finish',{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'});const j=await r.json();$('#crmsg').textContent=r.ok?'Finishing after the current job, then sending done.':(j.error||'could not finish');launch()};
$('#crf').onsubmit=async e=>{e.preventDefault();const t=$('#crt').value.trim(),m=$('#crmsg');m.textContent='';
 if(!t){m.textContent='Describe the change first.';return}
 const r=await fetch('/api/request',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({text:t})});
 const j=await r.json();if(!r.ok){m.textContent=j.error||'could not send';return}
 $('#crt').value='';m.textContent='Sent. The factory builds it after the current job.';launch()};
$('#newrun').onclick=()=>{$('#start').style.display=$('#start').style.display==='none'?'':'none'};
$('#f').onsubmit=async e=>{e.preventDefault();const repo=$('#repo').value.trim(),prob=$('#prob').value.trim(),m=$('#msg');m.textContent='';
 if(!repo&&!prob){m.textContent='Enter a GitHub link or a problem statement (at least one is required).';return}
 $('#go').disabled=true;
 const r=await fetch('/api/start',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({repo_url:repo,problem:prob,push:$('#push').checked})});
 const j=await r.json();if(!r.ok){m.textContent=j.error||'could not start';$('#go').disabled=false;return}
 waitPrefix=j.prefix;cur=null;$('#app').innerHTML='<p>Starting the factory… cloning and planning. The board appears as soon as the first stage begins.</p>';launch();tick()};
async function tick(){try{launch();await loadRuns();if(!cur)return;const v=await (await fetch('/api/run/'+cur)).json();render(v);$('#upd').textContent='updated '+new Date().toLocaleTimeString()}catch(e){$('#upd').textContent='error: '+e}}
function render(v){const st=$('#status');st.textContent=v.status;st.className='pill s-'+v.status;
 const tk=v.tasks,cnt=k=>tk.filter(t=>t.state===k).length;
 let h=`<div class="kpis"><div class="kpi"><b>${fmt(v.elapsed)}</b><span>elapsed</span></div><div class="kpi"><b>${cnt('done')}/${tk.length}</b><span>tasks done</span></div>
 <div class="kpi"><b>${v.tests.passed}/${v.tests.total}</b><span>tests passing</span></div><div class="kpi"><b>${v.rounds.length}</b><span>QA rounds</span></div>
 <div class="kpi"><b>${v.calls}</b><span>model calls</span></div><div class="kpi"><b>${v.tokens.toLocaleString()}</b><span>tokens</span></div><div class="kpi"><b style="font-size:14px">${esc(v.model||'-')}</b><span>model</span></div></div>
 <h2>Problem statement</h2><div class="req">${esc(v.request)}</div>
 <h2>Factory overview — agents &amp; stages</h2><div class="flow">`+
 v.agents.map((a,i)=>`${i?'<div class="arrow">➜</div>':''}<div class="agent ${a.status}"><h3>${esc(a.name)}</h3><p>${esc(a.role)}</p><span class="pill s-${a.status}">${a.status}</span>
  <small>${a.runs?`ran ${a.runs}× · ${fmt(a.seconds)}`:'not started'}</small>${a.calls?`<small>${a.calls} model calls · ${a.tokens.toLocaleString()} tokens</small>`:''}${a.detail?`<small>${esc(a.detail.slice(0,110))}</small>`:''}</div>`).join('')+`</div>
 <h2>Board — tasks by state</h2><div class="board">`+
 v.columns.map(c=>{const items=tk.filter(t=>t.state===c);return `<div class="col"><h4>${LABEL[c]}<em>${items.length}</em></h4>`+items.map(t=>`<div class="ticket"><div class="k">${esc(t.id)} · Coder</div><b>${esc(t.title)}</b><div>`+
  (t.criteria||[]).map(c=>{const x=v.criteria.find(y=>y.id===c)||{};return `<span class="chip ${x.status||''}" title="${esc(v.crit_text[c]||'')}">${esc(c)}</span>`}).join('')+`</div>
  <small>${esc([...(t.files||[]),...(t.new_files||[])].join(', '))}</small>${t.depends_on&&t.depends_on.length?`<small>depends on ${esc(t.depends_on.join(', '))}</small>`:''}
  ${t.history.length?`<small>↳ ${esc(t.history[t.history.length-1].why)}</small>`:''}</div>`).join('')+`</div>`}).join('')+`</div>
 <div class="two"><div><h2>Acceptance criteria &amp; tests</h2><table><tr><th>ID</th><th>Criterion</th><th>Status</th><th>Tests</th></tr>`+
 v.criteria.map(c=>`<tr><td>${esc(c.id)}</td><td>${esc(c.text)}</td><td><span class="pill s-${c.status==='pass'?'done':c.status==='pending'?'pending':'fail'}">${esc(c.status)}</span></td><td>${(c.tests||[]).map(esc).join('<br>')}</td></tr>`).join('')+`</table>
 <h2>QA rounds</h2><table><tr><th>Round</th><th>Verdict</th><th>Tests</th><th>Problems</th></tr>`+
 (v.rounds.map(r=>`<tr><td>${r.round}</td><td><span class="pill s-${r.verdict==='PASS'?'done':r.verdict==='FAIL'?'rework':'fail'}">${r.verdict}</span></td><td>${r.passed}/${r.total}</td><td><ul>${r.problems.map(p=>`<li>${esc(p.slice(0,220))}</li>`).join('')||'none'}</ul></td></tr>`).join('')||'<tr><td colspan=4>no round yet</td></tr>')+`</table>
 ${v.assumptions.length?`<h2>Assumptions the factory made</h2><ul>${v.assumptions.map(a=>`<li>${esc(a)}</li>`).join('')}</ul>`:''}
 ${v.ship?`<h2>Ship (second check)</h2><div class="req">${v.ship.ok?'✅ passed fresh-clone check':'❌ '+esc((v.ship.reasons||[]).join('; '))} · pushed: ${v.ship.pushed}</div>`:''}
 ${v.has_patch?`<p><a href="/api/patch/${v.id}" target="_blank">Open final.patch</a></p>`:''}</div>
 <div><h2>Activity</h2><div class="feed">`+v.feed.map(f=>`<div><time>${new Date(f.ts*1000).toLocaleTimeString()}</time>${esc(f.text)}</div>`).join('')+`</div></div></div>`;
 $('#app').innerHTML=h}
tick();setInterval(tick,2000);
</script></body></html>"""

if __name__ == "__main__":
    main()
