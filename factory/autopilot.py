"""Hands-off mode for the event: clone the private repo, build the problem, ship to main,
then keep watching for new GitHub issues and ship those too. No human in the loop.

    factory-auto --repo-url https://github.com/ORG/REPO --problem @problem.md

Env: GITHUB_TOKEN (private clone, push, issues), FACTORY_BASE_URL / FACTORY_API_KEY / FACTORY_MODEL.
Factory Floor reporting stays OFF unless FACTORY_FLOOR_ENABLED=1 (see reporter.py).
When the spec is unclear the factory DECIDES on purpose: assumptions are written to FACTORY.md
and factory-logs/. Nothing blocks waiting for a person."""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

from . import factory_logs, githubio, ship
from .config import load_settings
from .graph import STAGES
from .llm import build_llm
from .reporter import reporter_from_env
from .runner import run_factory
from .testrun import detect_commands


def _one_job(request: str, src: Path, llm, settings, reporter, token: str, base_dir: Path, tag: str,
             push: bool, branch: str) -> dict:
    run_dir = base_dir / tag
    out = run_factory(request, str(src), llm, settings, run_dir=str(run_dir), reporter=reporter)
    verdict, res = out.get("verdict"), {}
    if verdict == "PASS" and out.get("patch_path"):
        reporter.set_stage("ship", "Fresh-clone check, then push to main")
        test_cmd, glob_ = detect_commands(src, run_dir)
        res = ship.ship(src, out["patch_path"], run_dir, settings, test_cmd, glob_, token=token, push=push,
                        branch=branch, message=f"factory: {request.strip().splitlines()[0][:70]}",
                        before_commit=lambda: factory_logs.write_logs(src, run_dir, out, tag))
        out["ship"] = res
    else:   # even a failed attempt leaves a trail
        try:
            factory_logs.write_logs(src, run_dir, out, tag)
            if githubio.commit_all(src, f"factory: logs for unfinished job {tag}") and push:
                githubio.push_main(src, token, branch)
        except Exception:
            pass
    return out


_GH_LINK = re.compile(r"https://github\.com/[\w.-]+/[\w.-]+")


def _fresh_repo(path: Path) -> Path:
    """Empty local repo with one commit, for problems that come without a GitHub link."""
    path.mkdir(parents=True, exist_ok=True)
    if not (path / ".git").exists():
        githubio._run(["init", "-q"], cwd=path)
        githubio.set_identity(path)
        (path / "README.md").write_text("# New project\n\nBuilt by the factory.\n", encoding="utf-8")
        githubio.commit_all(path, "chore: start project")
    return path


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="factory-auto")
    ap.add_argument("--repo-url", default="", help="https URL, git@ SSH URL or owner/repo (optional if --problem is given)")
    ap.add_argument("--problem", default="", help="problem statement text or @file (optional if --repo-url is given)")
    ap.add_argument("--workdir", default=str(Path.home() / ".factory" / "auto"))
    ap.add_argument("--branch", default="main")
    ap.add_argument("--poll", type=int, default=30, help="seconds between GitHub issue checks")
    ap.add_argument("--max-minutes", type=int, default=480, help="hard stop; sends done at the end")
    ap.add_argument("--no-push", action="store_true", help="commit locally, never push (for rehearsals)")
    ap.add_argument("--no-issues", action="store_true")
    ap.add_argument("--watch", action="store_true", help="keep waiting for change requests even without a GitHub repo")
    a = ap.parse_args(argv)
    problem = Path(a.problem[1:]).read_text(encoding="utf-8") if a.problem.startswith("@") else a.problem
    problem = problem.strip()
    a.repo_url = a.repo_url.strip()
    if not a.repo_url and not problem:
        ap.error("give at least one of --repo-url or --problem")
    if not a.repo_url:               # no repo given: use a GitHub link written in the problem text, else start fresh
        m = _GH_LINK.search(problem)
        if m:
            a.repo_url = m.group(0).rstrip(".,);")
    if not a.repo_url:
        a.no_push = True             # nowhere to push; work in a new local repo
        a.no_issues = True

    token = os.getenv("GITHUB_TOKEN", "")
    settings = load_settings()
    llm = build_llm(settings)
    base = Path(a.workdir).resolve()
    base.mkdir(parents=True, exist_ok=True)
    reporter = reporter_from_env(STAGES, base, settings.model)
    reporter.start()
    summary = {"jobs": []}
    deadline = time.time() + a.max_minutes * 60
    inbox = base / "inbox"            # change requests dropped here (dashboard) are picked up like issues
    inbox.mkdir(parents=True, exist_ok=True)
    try:
        if a.repo_url:
            src = githubio.clone(a.repo_url, base / "repo", token)
            slug = githubio.parse_slug(a.repo_url)
            reporter.update(link=("repo", f"https://github.com/{slug}"))
        else:
            src, slug = _fresh_repo(base / "repo"), ""
        push = not a.no_push

        def run_job(tag: str, request: str) -> dict:
            try:
                return _one_job(request, src, llm, settings, reporter, token, base / "runs", tag, push, a.branch)
            except Exception as e:      # one bad job must not stop the factory from taking the next request
                reporter.update(now=f"{tag} crashed: {type(e).__name__}"[:200])
                return {"verdict": "BLOCKED", "message": f"{type(e).__name__}: {str(e)[:300]}"}

        if problem:
            out = run_job("job-problem", problem)
            summary["jobs"].append({"job": "problem", "verdict": out.get("verdict"), "ship": out.get("ship", {}).get("reasons")})
        seen: set[int] = set()
        watching = bool(slug) and not a.no_issues
        n_req = 0
        while time.time() < deadline and not (base / "STOP").exists():   # accept change requests until the deadline or a Finish
            work = []
            for f in sorted(inbox.glob("*.md")):
                text = f.read_text(encoding="utf-8", errors="replace").strip()
                f.rename(f.with_suffix(".done"))
                if text:
                    n_req += 1
                    work.append((f"job-request-{n_req}", f"Change request:\n\n{text}", None))
            if watching:
                for issue in githubio.fetch_issues(slug, token, seen):
                    seen.add(issue["number"])
                    work.append((f"job-issue-{issue['number']}", f"GitHub issue #{issue['number']}: {issue['title']}\n\n{issue['body']}", issue))
            if not work:
                if not watching and not a.watch:
                    break                  # nothing to watch: finish once the queue is empty
                reporter.update(now="Idle: watching for new issues and change requests")
                for _ in range(max(1, a.poll // 2)):      # short sleeps so Finish reacts quickly
                    if (base / "STOP").exists():
                        break
                    time.sleep(2)
                continue
            for tag, req, issue in work:
                reporter.update(now=f"Accepted {tag}: {req.splitlines()[0]}"[:200])
                out = run_job(tag, req)
                summary["jobs"].append({"job": tag, "verdict": out.get("verdict")})
                if issue and push and token:   # tell the requester what happened
                    githubio.comment_issue(slug, token, issue["number"],
                        f"Factory result: **{out.get('verdict')}**. {str(out.get('message') or '')[:600]}")
        failed = [j for j in summary["jobs"] if j["verdict"] != "PASS"]
        reporter.done(f"{len(summary['jobs']) - len(failed)}/{len(summary['jobs'])} jobs passed")
        print(json.dumps(summary, indent=2, default=str))
        return 0 if not failed else 1
    except Exception as e:
        reporter.update(status="blocked", now=f"{type(e).__name__}: {str(e)[:150]}")
        reporter.done(f"stopped: {type(e).__name__}: {str(e)[:300]}")
        print(f"factory-auto stopped: {type(e).__name__}: {str(e)[:300]}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
