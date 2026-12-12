import threading
import time

from factory.coder import schedule_tasks


def T(i, files=(), deps=()):
    return {"id": i, "files": list(files), "new_files": [], "depends_on": list(deps)}


def run(tasks, workers=2):
    lock, live, peak, order = threading.Lock(), [0], [0], []

    def work(t):
        with lock:
            live[0] += 1
            peak[0] = max(peak[0], live[0])
            order.append(("start", t["id"]))
        time.sleep(0.15)
        with lock:
            live[0] -= 1
            order.append(("end", t["id"]))
    schedule_tasks(tasks, work, workers)
    return peak[0], order


def test_independent_tasks_run_in_parallel_but_capped():
    peak, _ = run([T("T1", ["a.py"]), T("T2", ["b.py"]), T("T3", ["c.py"])], workers=2)
    assert peak == 2


def test_dependency_waits_for_its_parent():
    _, order = run([T("T1", ["a.py"]), T("T2", ["b.py"], deps=["T1"])])
    assert order.index(("end", "T1")) < order.index(("start", "T2"))


def test_same_file_tasks_never_overlap():
    peak, _ = run([T("T1", ["a.py"]), T("T2", ["a.py"])])
    assert peak == 1


def test_circular_dependencies_do_not_hang():
    peak, order = run([T("T1", ["a.py"], deps=["T2"]), T("T2", ["b.py"], deps=["T1"])])
    assert {i for k, i in order if k == "end"} == {"T1", "T2"}


def test_one_worker_is_sequential_and_errors_surface():
    assert run([T("T1", ["a"]), T("T2", ["b"])], workers=1)[0] == 1
    import pytest
    def boom(t): raise RuntimeError("x")
    with pytest.raises(RuntimeError):
        schedule_tasks([T("T1")], boom, 2)


def test_coder_runs_two_tasks_side_by_side_and_qa_reviews_each(tmp_path, monkeypatch):
    import json
    import subprocess
    from types import SimpleNamespace
    from factory.coder import make_coder

    repo, run = tmp_path / "repo", tmp_path / "run"
    repo.mkdir()
    for c in (["init", "-q"], ["config", "user.email", "t@t"], ["config", "user.name", "t"]):
        subprocess.run(["git", "-C", str(repo), *c], check=True)
    (repo / "seed.txt").write_text("x")
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-qm", "i"], check=True)

    lock, live, peak, fixes = threading.Lock(), [0], [0], []

    class LLM:
        def invoke(self, messages):
            text = "\n".join(m.content for m in messages)
            with lock:
                live[0] += 1
                peak[0] = max(peak[0], live[0])
            time.sleep(0.2)
            with lock:
                live[0] -= 1
            if "senior QA reviewer" in text:                      # per-task QA review
                if "=== a.py ===\nx = 1" in text:
                    body = {"findings": [{"severity": "High", "title": "no validation", "file": "a.py", "line": 1,
                                          "input": "''", "expected": "error", "actual": "crash"}]}
                else:
                    body = {"findings": []}
            else:                                                  # coder
                tid = "a" if "Implement ONLY this task:\n{\n \"id\": \"T1\"" in text else "b"
                if "independent QA review" in text:
                    fixes.append(tid)
                body = {"edits": [{"op": "create" if "independent QA review" not in text else "overwrite",
                                   "path": f"{tid}.py", "content": "fixed = 1\n" if "independent QA review" in text else "x = 1\n"}],
                        "notes": "ok"}
            return SimpleNamespace(content=json.dumps(body), usage_metadata={"input_tokens": 1, "output_tokens": 1})

    plan = {"request": "r", "criteria": [{"id": "AC1", "text": "t"}], "allowed_test_changes": [],
            "tasks": [{"id": "T1", "title": "a", "files": [], "new_files": ["a.py"], "criteria": ["AC1"], "depends_on": []},
                      {"id": "T2", "title": "b", "files": [], "new_files": ["b.py"], "criteria": ["AC1"], "depends_on": []}]}
    out = make_coder(LLM())({"repo_path": str(repo), "run_dir": str(run), "plan": plan, "round": 0, "qa_result": {}})
    ev = [json.loads(l) for l in (run / "events.jsonl").read_text().splitlines()]
    kinds = [(e["type"], e.get("task")) for e in ev]
    assert peak[0] == 2, "two coder/QA calls should overlap"
    for t in ("T1", "T2"):
        assert kinds.index(("task_end", t)) < kinds.index(("task_qa_start", t)) < kinds.index(("task_qa_end", t))
    assert fixes == ["a"], "the Critical/High finding on T1 triggers one immediate fix"
    assert (repo / "a.py").read_text() == "fixed = 1\n" and (repo / "b.py").exists()
    assert "message" in out
