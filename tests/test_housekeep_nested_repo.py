"""A git repository inside a task folder: what it tracks is somebody's source, whatever the outer repository knows of it."""
import subprocess

import pytest

from test_housekeep_rules import h


@pytest.fixture
def repo(tmp_path):
    inner = tmp_path / "game/out/task/clone"
    inner.mkdir(parents=True)

    def git(*args):
        subprocess.run(["git", "-C", str(inner), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args], check=True,
                       capture_output=True, **h.NO_WINDOW)
    git("init", "-q")
    (inner / "sub").mkdir()
    (inner / "sub/tracked.bin").write_bytes(b"x")
    git("add", ".")
    git("commit", "-qm", "x")
    (inner / "sub/loose.bin").write_bytes(b"x")
    return inner, h.Guard(dict(h.DEFAULTS, root=tmp_path / "game", agent_output=["out"]))


def test_what_a_nested_repository_tracks_is_protected_and_the_rest_is_not(repo):
    inner, guard = repo
    assert guard.why_protected(inner / "sub/tracked.bin") == "git-tracked"
    assert guard.why_protected(inner / "sub/loose.bin") == ""
    assert guard.why_protected(inner.parent / "beside.bin") == ""


def test_a_nested_repository_that_cannot_be_read_is_left_alone_whole(repo):
    inner, guard = repo
    (inner / ".git/HEAD").write_text("damaged")
    assert "could not be read" in guard.why_protected(inner / "sub/loose.bin")
