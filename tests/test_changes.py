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
    assert dashboard.Launcher.queue(tmp_path, "add dark mode").get("queued") is True
    assert "error" in dashboard.Launcher.queue(tmp_path, "   ")
    assert dashboard.Launcher.status(tmp_path)["queued"] == 1
    assert "error" in dashboard.Launcher.start(tmp_path, "", "second run", False)   # a run is active
    dashboard.Launcher.proc = None
    assert "error" in dashboard.Launcher.queue(tmp_path, "nobody home")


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


def test_dashboard_reattaches_to_live_run(tmp_path):
    import os
    wd = tmp_path / "auto" / "20260101-000000"
    wd.mkdir(parents=True)
    (wd / "pid").write_text(str(os.getpid()), encoding="utf-8")      # this process is certainly alive
    dashboard.Launcher.proc = dashboard.Launcher.workdir = None
    dashboard.Launcher.recover(tmp_path)
    assert dashboard.Launcher.workdir == wd and dashboard.Launcher.proc.poll() is None
    assert "error" in dashboard.Launcher.start(tmp_path, "", "second run", False)
    dashboard.Launcher.proc = dashboard.Launcher.workdir = None


def test_finish_writes_stop_and_autopilot_stops_watching(tmp_path, monkeypatch):
    class Alive:
        def poll(self):
            return None
    dashboard.Launcher.proc, dashboard.Launcher.workdir = Alive(), tmp_path
    assert dashboard.Launcher.finish().get("ok") and (tmp_path / "STOP").exists()
    dashboard.Launcher.proc = dashboard.Launcher.workdir = None
    monkeypatch.setattr(autopilot, "build_llm", lambda s: None)
    monkeypatch.setattr(autopilot, "_one_job", lambda *a, **k: {"verdict": "PASS"})
    # --watch would wait forever; the STOP file makes it finish right after the first job
    assert autopilot.main(["--workdir", str(tmp_path), "--problem", "x", "--watch"]) == 0
