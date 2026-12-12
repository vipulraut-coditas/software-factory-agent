"""Run the project's tests and parse JUnit XML. Plain code."""
from __future__ import annotations

import glob
import json
import os
import subprocess
import sys
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

from .gitutil import kill_tree


@dataclass
class TestRun:
    rc: int | None = None
    output: str = ""
    results: dict = field(default_factory=dict)  # id -> {"status": pass|fail|error|skip, "msg": str}
    found_xml: bool = False
    timed_out: bool = False


def detect_commands(repo, run_dir) -> tuple[str, str]:
    """Pick (test_cmd, junit_glob) from the project layout. Python/pytest is the
    fallback so brand-new projects work too."""
    repo = Path(repo)
    rd = str(run_dir).replace("\\", "/")
    py = sys.executable
    if (repo / "pom.xml").exists():
        return "mvn -q -B test", "target/surefire-reports/*.xml"
    if (repo / "build.gradle").exists() or (repo / "build.gradle.kts").exists():
        return "gradle test --no-daemon -q", "build/test-results/test/*.xml"
    pkg = repo / "package.json"
    if pkg.exists():
        try:
            data = json.loads(pkg.read_text(encoding="utf-8"))
            deps = {**data.get("dependencies", {}), **data.get("devDependencies", {})}
        except ValueError:
            deps = {}
        if "jest" in deps:
            return (f'npx jest --ci --reporters=default --reporters=jest-junit',
                    "junit.xml")  # needs jest-junit; BLOCKED with a clear message otherwise
        if "vitest" in deps:
            return f'npx vitest run --reporter=junit --outputFile="{rd}/junit/results.xml"', f"{rd}/junit/*.xml"
    return (f'"{py}" -m pytest -q -p no:cacheprovider --continue-on-collection-errors --junitxml="{rd}/junit/results.xml"',
            f"{rd}/junit/*.xml")


def _expand(s: str, run_dir) -> str:
    return s.replace("{run_dir}", str(run_dir).replace("\\", "/"))


def find_xml(repo, junit_glob: str) -> list[str]:
    if os.path.isabs(junit_glob) or ":" in junit_glob[:3]:
        return glob.glob(junit_glob, recursive=True)
    return [str(p) for p in Path(repo).glob(junit_glob)]


def parse_junit(files: list[str]) -> dict:
    rank = {"pass": 0, "skip": 1, "fail": 2, "error": 3}
    res: dict = {}
    for f in files:
        try:
            root = ET.parse(f).getroot()
        except (ET.ParseError, OSError):
            continue
        for tc in root.iter("testcase"):
            tid = f"{tc.get('classname', '')}::{tc.get('name', '')}".strip(":")
            status, msg = "pass", ""
            for child in tc:
                if child.tag in ("failure", "error", "skipped"):
                    status = {"failure": "fail", "error": "error", "skipped": "skip"}[child.tag]
                    msg = (child.get("message") or child.text or "").strip()[:400]
                    break
            if tid not in res or rank[status] > rank[res[tid]["status"]]:
                res[tid] = {"status": status, "msg": msg}
    return res


def run_tests(repo, test_cmd: str, junit_glob: str, timeout: int = 600, run_dir=".") -> TestRun:
    test_cmd, junit_glob = _expand(test_cmd, run_dir), _expand(junit_glob, run_dir)
    for f in find_xml(repo, junit_glob):  # stale results must not count
        try:
            os.remove(f)
        except OSError:
            pass
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "CI": "1"}
    cmd = f'cmd.exe /s /c "{test_cmd}"' if os.name == "nt" else test_cmd
    tr = TestRun()
    try:
        proc = subprocess.Popen(cmd, shell=os.name != "nt", cwd=str(repo), stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                                errors="replace", env=env)
    except OSError as e:
        tr.output = f"could not start test command: {e}"
        return tr
    try:
        tr.output, _ = proc.communicate(timeout=timeout)
        tr.rc = proc.returncode
    except subprocess.TimeoutExpired:
        kill_tree(proc)
        tr.output = (proc.communicate()[0] or "") + f"\n[factory] test command timed out after {timeout}s"
        tr.timed_out = True
    files = find_xml(repo, junit_glob)
    tr.found_xml = bool(files)
    tr.results = parse_junit(files)
    tr.output = tr.output[-6000:]
    return tr
