"""Planner node: repo_map (code) -> pick files (model) -> plan (model) -> plan check (code)."""
from __future__ import annotations

import json
from pathlib import Path

from .gitutil import ls_files
from .models import FilesToRead, Plan
from .plan_check import check_plan
from .repo_map import build_repo_map
from .safety import is_secret, norm, read_text
from .structured import StructuredError, ask_json

SYS_SELECT = ("You are a senior engineer who plans changes. You write no code. Choose which files you "
              "must read to plan the request: at most 8, including the closest similar existing feature "
              "and its tests. Use only paths from the repo map. If the repo has no source yet, return an "
              "empty list.")

SYS_PLAN = (
    "You are a senior engineer who plans changes. You write no code. Nobody will answer questions: "
    "choose the smallest reasonable reading and record it in assumptions. Copy the pattern of the "
    "closest existing feature. Each pass condition covers one behaviour with an input and expected "
    "result, using real names. Include bad input, not found, not allowed and duplicate cases where "
    "they apply. No extra features, refactors or libraries. At most 8 conditions and 6 small tasks.\n"
    "Rules: criteria ids are AC1, AC2, ...; task ids are T1, T2, ...; every criterion must be listed "
    "in the 'criteria' of at least one task; 'files' are EXISTING repo files to change; 'new_files' are "
    "files to create (never put a new file in 'files'); 'depends_on' lists earlier task ids only; "
    "do not plan test files (a QA agent writes them); leave allowed_test_changes empty unless an "
    "existing test must change because the request changes old behaviour. If the repo is empty, plan a "
    "small conventional project layout in the language the request implies (Python if unspecified).")


def read_selected(repo, paths, tracked: set[str], max_files=8, per_file=8000, total=40000):
    out, used = [], 0
    for p in paths:
        p = norm(p)
        if p in tracked and not is_secret(p) and len(out) < max_files:
            text = read_text(repo, p, per_file)
            if used + len(text) > total:
                break
            used += len(text)
            out.append((p, text))
    return out


def make_planner(llm):
    def planner(state: dict) -> dict:
        repo, run_dir = Path(state["repo_path"]), state["run_dir"]
        request = state["request"]
        rmap = build_repo_map(repo)
        (Path(run_dir) / "repo_map.txt").write_text(rmap, encoding="utf-8")
        tracked = set(ls_files(repo))
        try:
            # a short file list: cap the reply so a repetition loop cannot run for minutes
            short = llm.bind(max_tokens=1500) if hasattr(llm, "bind") else llm
            sel = ask_json(short, f"REQUEST:\n{request}\n\nREPO MAP:\n{rmap}", SYS_SELECT, FilesToRead,
                           agent="planner.select", run_dir=run_dir)
            files = read_selected(repo, sel.files, tracked)
        except StructuredError:
            files = []  # reading files is a nicety; plan from the map alone
        blob = "\n\n".join(f"=== {p} ===\n{t}" for p, t in files) or "(no files read)"
        base = f"REQUEST:\n{request}\n\nREPO MAP:\n{rmap}\n\nFILES:\n{blob}"
        prompt, errors, plan = base, [], None
        for attempt in range(3):  # first try + 2 corrections
            try:
                plan = ask_json(llm, prompt, SYS_PLAN, Plan, agent="planner.plan", run_dir=run_dir)
            except StructuredError as e:
                errors = [str(e)]
                break
            plan.request = request
            errors = check_plan(plan, tracked, repo)
            if not errors:
                break
            prompt = (base + "\n\nYour previous plan was rejected by the plan checker:\n"
                      + "\n".join(f"- {e}" for e in errors) + "\n\nPrevious plan:\n"
                      + json.dumps(plan.model_dump(), indent=1) + "\n\nReturn a corrected full plan.")
        if errors:
            msg = "Planner could not produce a valid plan: " + "; ".join(errors[:6])
            return {"verdict": "BLOCKED", "message": msg, "repo_map": rmap}
        (Path(run_dir) / "plan.json").write_text(json.dumps(plan.model_dump(), indent=2), encoding="utf-8")
        return {"plan": plan.model_dump(), "repo_map": rmap}

    return planner
