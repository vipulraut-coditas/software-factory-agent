"""Plan check: plain code. Returns a list of error strings (empty = plan is OK)."""
from __future__ import annotations

from .models import Plan
from .safety import norm, path_problem

MAX_CRITERIA, MAX_TASKS = 8, 6


def check_plan(plan: Plan, repo_files: set[str], repo_path=".") -> list[str]:
    errs: list[str] = []
    repo_files = {norm(f) for f in repo_files}
    if not plan.criteria:
        errs.append("plan has no criteria")
    if not plan.tasks:
        errs.append("plan has no tasks")
    if len(plan.criteria) > MAX_CRITERIA:
        errs.append(f"{len(plan.criteria)} criteria; at most {MAX_CRITERIA} allowed")
    if len(plan.tasks) > MAX_TASKS:
        errs.append(f"{len(plan.tasks)} tasks; at most {MAX_TASKS} allowed")

    cids = [c.id for c in plan.criteria]
    tids = [t.id for t in plan.tasks]
    for label, ids in (("criterion", cids), ("task", tids)):
        for i in sorted({x for x in ids if ids.count(x) > 1}):
            errs.append(f"duplicate {label} id {i}")
        for i in ids:
            if not i.strip():
                errs.append(f"empty {label} id")
    for c in plan.criteria:
        if not c.text.strip():
            errs.append(f"criterion {c.id} has no text")

    covered: set[str] = set()
    created: set[str] = set()
    seen_tasks: list[str] = []
    for t in plan.tasks:
        for cid in t.criteria:
            if cid not in cids:
                errs.append(f"task {t.id} refers to unknown criterion {cid}")
            covered.add(cid)
        for d in t.depends_on:
            if d not in seen_tasks:
                errs.append(f"task {t.id} depends_on {d}, which is not an earlier task")
        for f in t.files:
            nf = norm(f)
            if nf not in repo_files and nf not in created:
                errs.append(f"task {t.id}: file '{f}' does not exist and no earlier task creates it "
                            "(put new files in new_files)")
            p = path_problem(repo_path, f)
            if p:
                errs.append(f"task {t.id}: {p}")
        for f in t.new_files:
            nf = norm(f)
            if nf in repo_files:
                errs.append(f"task {t.id}: new file '{f}' already exists (put it in files)")
            p = path_problem(repo_path, f)
            if p:
                errs.append(f"task {t.id}: {p}")
        created |= {norm(f) for f in t.new_files}
        seen_tasks.append(t.id)
    for cid in cids:
        if cid not in covered:
            errs.append(f"criterion {cid} is not covered by any task")
    for f in plan.allowed_test_changes:
        if norm(f) not in repo_files:
            errs.append(f"allowed_test_changes lists '{f}', which does not exist")
    return errs
