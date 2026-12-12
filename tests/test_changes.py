import json
from pathlib import Path

from factory import autopilot, dashboard, factory_logs


def test_scrub_hides_event_tokens():
    t = "llm_" + "a1" * 20 + " and ft_" + "b2" * 24
    out = factory_logs.scrub(t)
    assert "llm_a1" not in out and "ft_b2" not in out


def test_history_accumulates_across_jobs(tmp_path):
    repo, run = tmp_path / "repo", tmp_path / "run"
    run.mkdir(); repo.mkdir()
    (run / "request.txt").write_text("first request", encoding="utf-8")
    factory_logs.write_logs(repo, run, {"verdict": "PASS", "round": 1}, "job-problem")
    (run / "request.txt").write_text("Change request: add feature", encoding="utf-8")
    factory_logs.write_logs(repo, run, {"verdict": "FAIL", "round": 3}, "job-request-1")
    md = (repo / "FACTORY.md").read_text(encoding="utf-8")
    assert "Change history" in md and "job-problem" in md and "job-request-1" in md
    assert (repo / "factory-logs" / "history.jsonl").read_text().count("\n") == 2


def test_dashboard_queues_change_request_while_running(tmp_path):
    class Alive:
        def poll(self):
            return None
    dashboard.Launcher.proc, dashboard.Launcher.workdir = Alive(), tmp_path / "auto" / "x"
    dashboard.Launcher.workdir.mkdir(parents=True)
    r = dashboard.Launcher.start(tmp_path, "", "add dark mode", False)
    assert r.get("queued") is True
    assert len(list((dashboard.Launcher.workdir / "inbox").glob("*.md"))) == 1
    assert "error" in dashboard.Launcher.start(tmp_path, "https://github.com/a/b", "x", False)
    dashboard.Launcher.proc = None


def test_autopilot_builds_queued_request(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(autopilot, "build_llm", lambda s: None)
    monkeypatch.setattr(autopilot, "_one_job", lambda req, *a, **k: seen.append(req) or {"verdict": "PASS"})
    inbox = tmp_path / "inbox"; inbox.mkdir()
    (inbox / "a.md").write_text("add dark mode", encoding="utf-8")
    rc = autopilot.main(["--workdir", str(tmp_path), "--problem", "build a thing"])
    assert rc == 0
    assert seen[0] == "build a thing" and "add dark mode" in seen[1]
    assert (inbox / "a.done").exists()
