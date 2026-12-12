"""run_factory(): one call from problem statement to verdict, no human in the loop."""
from __future__ import annotations

import json
import time
from pathlib import Path

from . import gitutil, setup_env
from .config import Settings, load_settings
from .events import emit
from .graph import STAGES, build_graph
from .reporter import NullReporter, reporter_from_env
from .testrun import detect_commands


def run_factory(request: str, repo: str, llm, settings: Settings | None = None, *, test_cmd: str = "",
                junit_glob: str = "", standards: str = "", run_dir: str = "", apply: bool = False,
                reporter=None, install: bool = True) -> dict:
    settings = settings or load_settings()
    src = Path(repo).resolve()
    run_dir_p = Path(run_dir) if run_dir else Path.home() / ".factory" / "runs" / time.strftime("%Y%m%d-%H%M%S")
    run_dir_p = run_dir_p.resolve()
    if src in run_dir_p.parents or src == run_dir_p:
        raise ValueError("run_dir must be outside the repo")
    run_dir_p.mkdir(parents=True, exist_ok=True)
    emit(run_dir_p, "run_start", request=request[:500], model=settings.model)
    own_reporter = reporter is None
    if own_reporter:   # a NullReporter unless the user explicitly enabled Factory Floor reporting
        reporter = reporter_from_env(STAGES, run_dir_p, settings.model)
        reporter.start()
    work = gitutil.prepare_workcopy(src, run_dir_p / "work")
    if install:
        setup_env.install(work, run_dir_p)
        setup_env.pre_test(work)
        standards = standards or setup_env.find_project_rules(work)
    if not test_cmd:
        test_cmd, detected_glob = detect_commands(work, run_dir_p)
        junit_glob = junit_glob or detected_glob
    elif not junit_glob:
        junit_glob = "{run_dir}/junit/*.xml"
    (run_dir_p / "request.txt").write_text(request, encoding="utf-8")

    graph = build_graph(llm, settings, reporter)
    init = {"request": request, "repo_path": str(work), "test_cmd": test_cmd,
            "junit_glob": junit_glob, "run_dir": str(run_dir_p), "standards": standards,
            "round": 0, "verdict": "", "fix_list": [], "history": [], "findings_log": []}
    try:
        final = dict(graph.invoke(init, {"recursion_limit": 60}))
    except Exception as e:  # model server down, bad key, etc: end cleanly, never hang for a human
        final = {**init, "verdict": "BLOCKED", "message": f"{type(e).__name__}: {str(e)[:400]}"}
        try:
            final["baseline_commit"] = gitutil.head_commit(work)
        except Exception:
            pass
    patch_path = None
    if final.get("baseline_commit"):
        patch = gitutil.diff(work, final["baseline_commit"])
        patch_path = run_dir_p / "final.patch"
        patch_path.write_text(patch, encoding="utf-8")
        final["patch_path"] = str(patch_path)
        if apply and final.get("verdict") == "PASS" and patch.strip():
            final["applied_branch"] = apply_patch(src, patch_path, run_dir_p.name)
    summary = {k: final.get(k) for k in ("verdict", "message", "round", "patch_path", "applied_branch")}
    summary["run_dir"] = str(run_dir_p)
    summary["work_copy"] = str(work)
    (run_dir_p / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    final["summary"] = summary
    emit(run_dir_p, "run_end", verdict=final.get("verdict"), message=(final.get("message") or "")[:300])
    if own_reporter:   # one-shot CLI run: this run is the whole job
        reporter.done(f"{final.get('verdict')}: {(final.get('message') or '')[:300]}")
    return final


def apply_patch(src: Path, patch: Path, name: str) -> str:
    """Apply a passing patch to the user's repo on a NEW branch (never on their current one)."""
    if not (src / ".git").exists():
        gitutil.git(src, "apply", str(patch), check=False)
        return "(working tree)"
    branch = f"factory/{name}"
    gitutil.git(src, "checkout", "-b", branch)
    gitutil.git(src, "apply", "--index", str(patch))
    return branch
