import pytest

from factory import autopilot
from factory.dashboard import Launcher


def test_autopilot_requires_one_input(capsys):
    with pytest.raises(SystemExit) as e:
        autopilot.main([])
    assert e.value.code == 2


def test_launcher_requires_one_input(tmp_path):
    assert "error" in Launcher.start(tmp_path, "", "  ", False)


@pytest.mark.parametrize("bad", ["--evil", "http://evil.com/x/y", "a b", "file:///etc/passwd"])
def test_launcher_rejects_bad_repo_links(tmp_path, bad):
    assert "error" in Launcher.start(tmp_path, bad, "", False)


def test_github_link_found_in_problem_text():
    m = autopilot._GH_LINK.search("Please fix the bug in https://github.com/acme/widgets, thanks")
    assert m and m.group(0) == "https://github.com/acme/widgets"


def test_fresh_repo_has_a_commit(tmp_path):
    r = autopilot._fresh_repo(tmp_path / "r")
    from factory import gitutil
    assert gitutil.git(r, "log", "--oneline").strip()
