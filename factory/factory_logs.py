"""Write the audit trail the judges read: factory-logs/ and FACTORY.md inside the target repo.
No trail, no proof. Secrets are scrubbed before anything is written."""
from __future__ import annotations

import json
import re
import shutil
import time
from pathlib import Path

from .safety import SECRET_PATTERNS

_TOKEN_RE = re.compile(r"(sk-[A-Za-z0-9_-]{10,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|Bearer\s+[A-Za-z0-9._-]{16,}|\b(?:llm|ft)_[0-9a-f]{24,})")


def scrub(text: str) -> str:
    return _TOKEN_RE.sub("***", text)


def _copy(src: Path, dst: Path) -> None:
    try:
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(scrub(src.read_text(encoding="utf-8", errors="replace")), encoding="utf-8")
    except OSError:
        pass


def _prompts() -> str:
    from . import coder, planner, qa, verify
    items = [("planner: select files", planner.SYS_SELECT), ("planner: plan", planner.SYS_PLAN),
             ("qa: write tests", qa.SYS_QA), ("coder", coder.SYS_CODE), ("reviewer", verify.SYS_REVIEW)]
    return "\n\n".join(f"## {n}\n\n```\n{t}\n```" for n, t in items)


def write_logs(repo, run_dir, final: dict, tag: str = "") -> Path:
    """Copy run artefacts into <repo>/factory-logs/<tag>/ and refresh <repo>/FACTORY.md."""
    repo, run_dir = Path(repo), Path(run_dir)
    root = repo / "factory-logs"
    dest = root / (tag or run_dir.name)
    for name in ("request.txt", "plan.json", "baseline.json", "qa_tests.json", "usage.jsonl",
                 "summary.json", "install.log", "ship.json", "floor-events.jsonl", "events.jsonl", "rejected_replies.log"):
        if (run_dir / name).is_file():
            _copy(run_dir / name, dest / name)
    for rep in sorted(run_dir.glob("round_*")):
        for f in rep.glob("report.*"):
            _copy(f, dest / rep.name / f.name)
    if (run_dir / "final.patch").is_file():
        _copy(run_dir / "final.patch", dest / "final.patch")
    root.mkdir(parents=True, exist_ok=True)
    _add_history(root, run_dir, final, tag or run_dir.name)
    (root / "prompts.md").write_text("# Prompts used by each agent\n\n" + _prompts() + "\n", encoding="utf-8")
    write_factory_md(repo, run_dir, final)
    return dest


def _add_history(root: Path, run_dir: Path, final: dict, tag: str) -> None:
    """One line per job (initial problem, every issue, every change request): the running ledger."""
    try:
        req = (run_dir / "request.txt").read_text(encoding="utf-8", errors="replace").strip().splitlines()
    except OSError:
        req = []
    entry = {"tag": tag, "request": scrub(" ".join(req)[:160]), "verdict": final.get("verdict"),
             "rounds": final.get("round"), "time": time.strftime("%Y-%m-%d %H:%M:%S")}
    path = root / "history.jsonl"
    rows = []
    if path.is_file():
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if r.get("tag") != tag:
                rows.append(r)
    rows.append(entry)
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")


def _history_lines(repo: Path) -> list[str]:
    path = repo / "factory-logs" / "history.jsonl"
    rows = []
    if path.is_file():
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                rows.append(json.loads(line))
            except ValueError:
                pass
    if not rows:
        return ["- (none yet)"]
    out = ["| # | Job | Request | Verdict | Rounds | Time |", "|---|---|---|---|---|---|"]
    for i, r in enumerate(rows, 1):
        out.append(f"| {i} | {r.get('tag')} | {str(r.get('request','')).replace('|','/')} | {r.get('verdict')} | {r.get('rounds')} | {r.get('time')} |")
    return out


def _load(p: Path):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def write_factory_md(repo, run_dir, final: dict) -> None:
    """FACTORY.md: how it works, how it tested itself, decisions + assumptions, where it got stuck."""
    repo, run_dir = Path(repo), Path(run_dir)
    plan, qa = _load(run_dir / "plan.json"), _load(run_dir / "qa_tests.json")
    tokens = calls = 0
    u = run_dir / "usage.jsonl"
    if u.is_file():
        for line in u.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                r = json.loads(line)
                calls += 1
                tokens += int(r.get("tokens", 0))
            except ValueError:
                pass
    assumptions = list(dict.fromkeys((plan.get("assumptions") or []) + (qa.get("assumptions") or [])))
    stuck = []
    for rep in sorted(run_dir.glob("round_*/report.json")):
        d = _load(rep)
        if d.get("verdict") != "PASS":
            stuck.append(f"- {rep.parent.name}: {d.get('verdict')} — " + "; ".join(map(str, d.get("problems", [])))[:300])
    lines = [
        "# FACTORY.md", "",
        "## How the factory works",
        "A LangGraph pipeline of independent agents, all on open-weight models behind one OpenAI-compatible URL:",
        "`plan` (Planner) → `baseline` (run existing tests) → `write_tests` (QA agent, writes tests before code)",
        "→ `code` (Coder) → `verify` (plain-code gate + a separate reviewer model call) → fresh-clone check → push.",
        "Verdicts are decided by code, never by the model.", "",
        "## How it tested its own work",
        "- Baseline run of the repo's existing tests; any previously passing test that now fails blocks the push.",
        "- QA agent writes tests for each acceptance criterion BEFORE the coder runs; the coder cannot edit tests.",
        "- Every criterion needs a passing test. Existing test files may not be weakened.",
        "- A second, independent check re-runs everything on a fresh clone before any push.", "",
        "## Decisions and assumptions",
    ]
    lines += [f"- {a}" for a in assumptions] or ["- (none recorded)"]
    lines += ["", "## Change history (every request the factory accepted, oldest first)"] + _history_lines(repo)
    lines += ["", "## Where it got stuck"] + (stuck or ["- Nothing: every round passed the gate."])
    lines += ["", "## Result", f"- Verdict: {final.get('verdict')}", f"- Rounds: {final.get('round')}",
              f"- Model calls: {calls}, tokens: {tokens}", f"- Message: {final.get('message') or '-'}", "",
              "Full prompts and per-round reports are in `factory-logs/`.", ""]
    (repo / "FACTORY.md").write_text(scrub("\n".join(lines)), encoding="utf-8")
