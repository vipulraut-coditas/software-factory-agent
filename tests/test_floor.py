import json
import subprocess
import sys
from pathlib import Path

import pytest

from factory import factory_logs, githubio, setup_env, ship
from factory.reporter import FloorReporter, NullReporter, reporter_from_env


# ---------------------------------------------------------------- reporter
def test_reporter_is_off_by_default(monkeypatch):
    for k in ("FACTORY_FLOOR_ENABLED", "FACTORY_FLOOR_URL", "FACTORY_TOKEN", "FACTORY_FLOOR_DRY_RUN"):
        monkeypatch.delenv(k, raising=False)
    assert isinstance(reporter_from_env(["a"], "."), NullReporter)
    monkeypatch.setenv("FACTORY_FLOOR_ENABLED", "1")          # enabled but no url/token: still off
    assert isinstance(reporter_from_env(["a"], "."), NullReporter)
    monkeypatch.setenv("FACTORY_FLOOR_URL", "http://x:8787")  # url but no token: still off
    assert isinstance(reporter_from_env(["a"], "."), NullReporter)


def test_reporter_payloads_and_dry_run(tmp_path):
    sent = []
    r = FloorReporter("http://srv:8787", "secret", ["plan", "code"], tmp_path, "qwen", send=lambda u, b: sent.append((u, b)))
    r.start(); r.set_stage("code", "x" * 500); r.update(tests=(3, 1), link=("repo", "http://r")); r.heartbeat()
    r.done("ok"); r._stop.set()
    types = [b["type"] for _, b in sent]
    assert types[0] == "pipeline" and "stage_change" in types and types[-1] == "done"
    hb = [b for _, b in sent if b["type"] == "heartbeat"][-1]
    assert len(hb["now"]) <= 200 and hb["tests"] == {"passed": 3, "failed": 1}
    assert hb["status"] in ("working", "done") and "cost_usd" not in json.dumps(hb)
    assert all(u == "http://srv:8787/v1/events" for u, _ in sent)
    assert "secret" not in json.dumps([b for _, b in sent])


def test_reporter_never_raises_on_network_error(tmp_path):
    r = FloorReporter("http://127.0.0.1:9", "t", ["plan"], tmp_path)
    r.heartbeat(); r.done("x")  # connection refused must be swallowed


def test_reporter_dry_run_writes_file_not_network(tmp_path, monkeypatch):
    monkeypatch.setenv("FACTORY_FLOOR_ENABLED", "1"); monkeypatch.setenv("FACTORY_FLOOR_DRY_RUN", "1")
    r = reporter_from_env(["plan"], tmp_path, "m"); r.heartbeat(); r.done("d")
    lines = (tmp_path / "floor-events.jsonl").read_text().splitlines()
    assert json.loads(lines[-1])["type"] == "done"


# ---------------------------------------------------------------- github io
def test_parse_slug():
    assert githubio.parse_slug("https://github.com/o/r.git") == "o/r"
    assert githubio.parse_slug("git@github.com:o/r.git") == "o/r"
    assert githubio.parse_slug("o/r") == "o/r"
    with pytest.raises(ValueError):
        githubio.parse_slug("nonsense")


def test_logs_scrub_secrets():
    assert "ghp_" not in factory_logs.scrub("token ghp_" + "a" * 30)
    assert "sk-or" not in factory_logs.scrub("key sk-or-v1-" + "b" * 30)


def test_project_rules_found(tmp_path):
    f = tmp_path / "node_modules" / "@scope" / "ui" / "agents"
    f.mkdir(parents=True); (f / "llms.txt").write_text("use <Button> never raw <button>")
    assert "never raw" in setup_env.find_project_rules(tmp_path)


def test_install_detect(tmp_path):
    (tmp_path / "pnpm-lock.yaml").write_text("")
    assert setup_env.detect_install(tmp_path).startswith("pnpm install")


# ---------------------------------------------------------------- ship: second check before push
def _git(cwd, *a):
    return subprocess.run(["git", "-C", str(cwd), *a], capture_output=True, text=True, check=True).stdout


def _origin_and_clone(tmp_path):
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    seed = tmp_path / "seed"; seed.mkdir()
    (seed / "calc.py").write_bytes(b"def add(a, b):\n    return a + b\n")
    (seed / "test_calc.py").write_bytes(b"from calc import add\n\ndef test_add():\n    assert add(1, 2) == 3\n")
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=seed, check=True)
    _git(seed, "config", "user.name", "t"); _git(seed, "config", "user.email", "t@t")
    _git(seed, "add", "-A"); _git(seed, "commit", "-qm", "seed"); _git(seed, "remote", "add", "origin", str(origin))
    _git(seed, "push", "-q", "origin", "main")
    clone = githubio.clone(str(origin), tmp_path / "clone")
    return origin, clone


def _baseline(run_dir):
    run_dir.mkdir(exist_ok=True)
    (run_dir / "baseline.json").write_text(json.dumps({"tests": {"test_calc::test_add": "pass"}}))


def _patch(clone, tmp_path, new_body):
    p = tmp_path / "x.patch"
    (clone / "calc.py").write_bytes(new_body.encode())
    p.write_bytes(subprocess.run(["git", "-C", str(clone), "diff"], capture_output=True, check=True).stdout)
    _git(clone, "checkout", "--", "calc.py")
    return p


def test_ship_pushes_commit_with_bot_identity(tmp_path, settings):
    origin, clone = _origin_and_clone(tmp_path)
    run = tmp_path / "run"; _baseline(run)
    patch = _patch(clone, tmp_path, "def add(a, b):\n    return a + b\n\n\ndef mul(a, b):\n    return a * b\n")
    cmd = f'"{sys.executable}" -m pytest -q -p no:cacheprovider --junitxml="{{run_dir}}/junit/r.xml"'
    res = ship.ship(clone, patch, run, settings, cmd, "{run_dir}/junit/*.xml", push=True)
    assert res["ok"] and res["pushed"], res
    log = _git(origin, "log", "-1", "--format=%an")
    assert log.strip() == githubio.BOT_NAME


def test_ship_rolls_back_when_second_check_fails(tmp_path, settings):
    origin, clone = _origin_and_clone(tmp_path)
    run = tmp_path / "run"; _baseline(run)
    patch = _patch(clone, tmp_path, "def add(a, b):\n    return a - b\n")   # breaks the existing test
    before = _git(origin, "rev-parse", "main")
    cmd = f'"{sys.executable}" -m pytest -q -p no:cacheprovider --junitxml="{{run_dir}}/junit/r.xml"'
    res = ship.ship(clone, patch, run, settings, cmd, "{run_dir}/junit/*.xml", push=True)
    assert not res["ok"] and not res["pushed"]
    assert _git(origin, "rev-parse", "main") == before             # nothing reached main
    assert _git(clone, "rev-parse", "HEAD").strip() == before.strip()  # local commit rolled back
