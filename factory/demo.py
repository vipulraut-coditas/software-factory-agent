"""Offline end-to-end demo with a scripted model: shows every stage, a QA rejection and a rework round
on the dashboard without needing a model server.   python -m factory.demo [--delay 4]"""
from __future__ import annotations

import argparse
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from .config import Settings
from .fakes import ScriptedLLM
from .runner import run_factory

REPO = {"text_utils.py": "def title_case(s):\n    return ' '.join(w.capitalize() for w in s.split())\n",
        "tests/test_text_utils.py": "from text_utils import title_case\n\n\ndef test_title_case():\n    assert title_case('a b') == 'A B'\n"}
REQUEST = ("Add slugify(text) to text_utils.py: lowercase, punctuation removed, words joined by single hyphens. "
           "Add word_count(text): number of words, 0 for empty or whitespace-only text.")
PLAN = {"request": REQUEST,
        "criteria": [{"id": "AC1", "text": "slugify('Hello World') returns 'hello-world'"},
                     {"id": "AC2", "text": "slugify removes punctuation and collapses spaces: slugify(' Hi,  there! ') == 'hi-there'"},
                     {"id": "AC3", "text": "word_count('a b  c') returns 3 (repeated spaces ignored)"},
                     {"id": "AC4", "text": "word_count('') and word_count('   ') return 0"}],
        "tasks": [{"id": "T1", "title": "Implement slugify", "files": ["text_utils.py"], "new_files": [], "criteria": ["AC1", "AC2"], "depends_on": []},
                  {"id": "T2", "title": "Implement word_count", "files": ["text_utils.py"], "new_files": [], "criteria": ["AC3", "AC4"], "depends_on": ["T1"]}],
        "allowed_test_changes": [], "assumptions": ["Only ASCII letters and digits are kept by slugify.", "Whitespace-only text counts as empty."]}
TESTS = {"files": [{"path": "tests/test_new_features.py", "content": (
    "from text_utils import slugify, word_count\n\n\n"
    "def test_ac1_slugify_basic():\n    assert slugify('Hello World') == 'hello-world'\n\n\n"
    "def test_ac2_slugify_punctuation_and_spaces():\n    assert slugify(' Hi,  there! ') == 'hi-there'\n\n\n"
    "def test_ac3_word_count_repeated_spaces():\n    assert word_count('a b  c') == 3\n\n\n"
    "def test_ac4_word_count_empty():\n    assert word_count('') == 0\n    assert word_count('   ') == 0\n")}],
    "tests": [{"criterion": "AC1", "name": "test_ac1_slugify_basic"}, {"criterion": "AC2", "name": "test_ac2_slugify_punctuation_and_spaces"},
              {"criterion": "AC3", "name": "test_ac3_word_count_repeated_spaces"}, {"criterion": "AC4", "name": "test_ac4_word_count_empty"}],
    "assumptions": []}
BASE = "def title_case(s):\n    return ' '.join(w.capitalize() for w in s.split())\n"
SLUG = "\n\ndef slugify(text):\n    import re\n    return '-'.join(re.findall(r'[a-z0-9]+', text.lower()))\n"
BUG = "\n\ndef word_count(text):\n    return len(text.split(' '))\n"       # wrong: '' -> 1, 'a b  c' -> 4
FIXED = "\n\ndef word_count(text):\n    return len(text.split())\n"
CODE = [{"edits": [{"op": "patch", "path": "text_utils.py", "search": BASE, "replace": BASE + SLUG}], "notes": "added slugify"},
        {"edits": [{"op": "patch", "path": "text_utils.py", "search": BASE + SLUG, "replace": BASE + SLUG + BUG}], "notes": "added word_count (naive split)"},
        {"edits": [{"op": "patch", "path": "text_utils.py", "search": BUG, "replace": FIXED}], "notes": "word_count: split on any whitespace"}]


class SlowLLM:
    def __init__(self, inner, delay):
        self.inner, self.delay = inner, delay

    def invoke(self, messages, *a, **k):
        time.sleep(self.delay)
        return self.inner.invoke(messages, *a, **k)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="factory-demo")
    ap.add_argument("--delay", type=float, default=4.0, help="seconds per fake model call, so you can watch the board")
    a = ap.parse_args(argv)
    tmp = Path(tempfile.mkdtemp(prefix="factory-demo-repo-"))
    for rel, body in REPO.items():
        (tmp / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp / rel).write_bytes(body.encode())
    subprocess.run(["git", "init", "-q"], cwd=tmp, check=True)
    subprocess.run(["git", "-c", "user.name=d", "-c", "user.email=d@d", "add", "-A"], cwd=tmp, check=True)
    subprocess.run(["git", "-c", "user.name=d", "-c", "user.email=d@d", "commit", "-qm", "init"], cwd=tmp, check=True)
    rules = [("Choose which files you must read", {"files": ["text_utils.py", "tests/test_text_utils.py"]}),
             ("Nobody will answer questions", PLAN), ("senior QA engineer", TESTS),
             ("senior software engineer implementing", CODE), ("senior QA reviewer", {"findings": []})]
    llm = SlowLLM(ScriptedLLM(rules), a.delay)
    run_dir = Path.home() / ".factory" / "runs" / f"demo-{time.strftime('%H%M%S')}"
    s = Settings(model="scripted-demo", test_timeout=120, max_rounds=3)
    out = run_factory(REQUEST, str(tmp), llm, s, run_dir=str(run_dir), install=False)
    print(out["summary"])
    return 0 if out["verdict"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
