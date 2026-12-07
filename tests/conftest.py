import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest
from standin import render

STANDIN = Path(__file__).with_name("standin.py")
GIT = shutil.which("git") or "git"
PYPROJECT = '[project]\nname = "demo"\nversion = "0.1.0"\ndependencies = [\n{}]\n'


def git(repo, *args, check=True):
    result = subprocess.run(
        [GIT, "-C", str(repo), *args], check=False, capture_output=True, text=True
    )
    if check and result.returncode:
        raise AssertionError(f"git {' '.join(args)} failed:\n{result.stdout}{result.stderr}")
    return result


def lockfile(versions, tool="uv"):
    """A lockfile in the stand-in's format."""
    return render(versions, tool)


def pyproject(*dependencies):
    return PYPROJECT.format("".join(f'    "{name}",\n' for name in dependencies))


def write(folder, files):
    """Write each file, or delete it if its text is None."""
    for name, text in files.items():
        if text is None:
            (folder / name).unlink()
            continue
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(text)


def commit(repo, files, message):
    write(repo, files)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", message)


def diverge(repo, base, ours, theirs):
    """Commit `base` on main, `theirs` on a new branch `feature`, then `ours` on main."""
    commit(repo, base, "Base")
    git(repo, "switch", "-q", "-c", "feature")
    commit(repo, theirs, "Theirs")
    git(repo, "switch", "-q", "main")
    commit(repo, ours, "Ours")


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """git config that is the test's own, and no leftovers from the environment."""
    config = tmp_path / "gitconfig"
    config.write_text("[user]\n\tname = Alice\n\temail = alice@example.com\n")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    # Where the driver makes its scratch folder, in this process and in the ones git starts.
    scratch = tmp_path / "tmp"
    scratch.mkdir()
    monkeypatch.setenv("TMPDIR", str(scratch))
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))
    for name in list(os.environ):
        if name.startswith(("FAKE_", "GITHEAD_")) or name in ("GIT_DIR", "GIT_WORK_TREE"):
            monkeypatch.delenv(name)
    return config


@pytest.fixture
def bin_dir(tmp_path, monkeypatch):
    """Stand-ins for uv, poetry and pixi, plus git, as the whole PATH next to the folder that
    holds relock. Delete a file here to take a tool away."""
    path = tmp_path / "bin"
    path.mkdir()
    for tool in ("uv", "poetry", "pixi"):
        (path / tool).write_text(f'#!/bin/sh\nexec "{sys.executable}" "{STANDIN}" {tool} "$@"\n')
    (path / "git").write_text(f'#!/bin/sh\nexec "{GIT}" "$@"\n')
    for script in path.iterdir():
        script.chmod(0o755)
    monkeypatch.setenv("PATH", os.pathsep.join([str(path), os.path.dirname(sys.executable)]))
    monkeypatch.setenv("RELOCK_TEST_LOG", str(tmp_path / "calls.jsonl"))
    return path


@pytest.fixture
def calls(tmp_path, bin_dir):
    """The calls the stand-ins received, each with its arguments, folder and the files it saw."""
    log = tmp_path / "calls.jsonl"

    def read():
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    return read


@pytest.fixture
def repo(tmp_path, bin_dir, monkeypatch):
    """An empty repository on `main`, which is also the current folder."""
    path = tmp_path / "repo"
    git(tmp_path, "init", "-q", "-b", "main", str(path))
    monkeypatch.chdir(path)
    return path
