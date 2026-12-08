import os
import shlex
import sys
import tempfile
import time
from pathlib import Path

import pytest
from conftest import commit, git, lockfile, pyproject

import relock.driver
from relock.cli import main

LINES = "uv.lock merge=relock\npoetry.lock merge=relock\npixi.lock merge=relock\n"


def config(repo, scope="--local"):
    return git(repo, "config", scope, "--get-regexp", r"^merge\.", check=False).stdout


def exits_two(argv, capsys):
    with pytest.raises(SystemExit) as exc:
        main(argv)
    assert exc.value.code == 2
    return capsys.readouterr().err


def test_install_sets_up_this_repository(repo, isolated, capsys):
    assert main(["install"]) == 0
    assert (repo / ".gitattributes").read_text() == LINES
    driver = shlex.quote(str(Path(sys.executable).with_name("relock")))
    assert config(repo).splitlines() == [
        "merge.relock.name relock: lock Python lockfiles again",
        f"merge.relock.driver {driver} merge-driver -- %O %A %B %P",
    ]
    assert git(repo, "check-attr", "merge", "--", "uv.lock").stdout == "uv.lock: merge: relock\n"
    assert "merge" not in isolated.read_text()
    output = capsys.readouterr().out
    assert ".gitattributes: added uv.lock, poetry.lock, pixi.lock" in output
    assert "Commit .gitattributes" in output


def test_install_skips_lockfiles_whose_tool_is_missing(repo, bin_dir, capsys):
    (bin_dir / "poetry").unlink()
    (bin_dir / "pixi").unlink()
    assert main(["install"]) == 0
    assert (repo / ".gitattributes").read_text() == "uv.lock merge=relock\n"
    output = capsys.readouterr().out
    assert "Skipped poetry.lock: poetry is not on PATH." in output
    assert "Skipped pixi.lock: pixi is not on PATH." in output


def test_install_keeps_existing_attributes_and_runs_twice(repo, capsys):
    (repo / ".gitattributes").write_bytes(b"*.png binary\r\nuv.lock merge=relock\r\n# caf\xe9")
    assert main(["install"]) == 0
    # No newline is added at the end, so uninstall can restore the file exactly.
    expected = b"*.png binary\r\nuv.lock merge=relock\r\n# caf\xe9\npoetry.lock merge=relock\n"
    assert (repo / ".gitattributes").read_bytes() == expected + b"pixi.lock merge=relock"
    before = config(repo)
    capsys.readouterr()
    assert main(["install"]) == 0
    assert (repo / ".gitattributes").read_bytes() == expected + b"pixi.lock merge=relock"
    assert config(repo) == before
    output = capsys.readouterr().out
    assert ".gitattributes: already has uv.lock, poetry.lock, pixi.lock" in output
    assert "Commit" not in output


def test_install_global_leaves_the_repository_config_alone(repo, isolated):
    assert main(["install", "--global"]) == 0
    assert config(repo) == ""
    assert "merge.relock.driver" in config(repo, "--global")
    assert (repo / ".gitattributes").read_text() == LINES


def test_install_from_a_subfolder_writes_the_top_level_file(repo, monkeypatch):
    (repo / "src").mkdir()
    monkeypatch.chdir(repo / "src")
    assert main(["install"]) == 0
    assert (repo / ".gitattributes").exists() and not (repo / "src" / ".gitattributes").exists()


def test_a_gitattributes_that_cannot_be_read_exits_two(repo, capsys):
    (repo / ".gitattributes").mkdir()
    assert exits_two(["install"], capsys).startswith("relock: ")
    assert config(repo) == ""


def test_install_needs_a_lock_tool(repo, bin_dir, capsys):
    for tool in ("uv", "poetry", "pixi"):
        (bin_dir / tool).unlink()
    assert "relock: none of uv, poetry, pixi is on PATH" in exits_two(["install"], capsys)
    assert not (repo / ".gitattributes").exists()
    assert config(repo) == ""


def test_install_needs_relock_on_path(repo, bin_dir, monkeypatch, capsys):
    monkeypatch.setenv("PATH", str(bin_dir))
    assert "relock is not on PATH" in exits_two(["install"], capsys)
    assert not (repo / ".gitattributes").exists()


def test_outside_a_repository_exits_two(tmp_path, bin_dir, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    for command in ("install", "uninstall", "resolve", "status"):
        assert exits_two([command], capsys).startswith("relock: ")
    assert not (tmp_path / ".gitattributes").exists()


def test_a_symlinked_gitattributes_is_left_alone(repo, tmp_path, capsys):
    target = tmp_path / "elsewhere"
    target.write_text("uv.lock merge=relock\n")
    (repo / ".gitattributes").symlink_to(target)
    for command in ("install", "uninstall"):
        assert ".gitattributes is a symbolic link" in exits_two([command], capsys)
    assert target.read_text() == "uv.lock merge=relock\n"
    assert config(repo) == ""


@pytest.mark.parametrize("end", [b"\n", b""])
def test_uninstall_removes_exactly_what_install_added(repo, capsys, end):
    original = b"*.png binary\r\n# keep this, caf\xe9" + end
    (repo / ".gitattributes").write_bytes(original)
    git(repo, "config", "merge.other.driver", "other %O %A %B")
    git(repo, "config", "user.name", "Bob")
    before = git(repo, "config", "--local", "--list").stdout
    assert main(["install"]) == 0
    assert main(["uninstall"]) == 0
    assert (repo / ".gitattributes").read_bytes() == original
    assert git(repo, "config", "--local", "--list").stdout == before
    assert '[merge "relock"]' not in (repo / ".git" / "config").read_text()
    output = capsys.readouterr().out
    assert ".gitattributes: removed uv.lock, poetry.lock, pixi.lock" in output
    assert "Removed merge.relock from this repository's git config." in output


def test_uninstall_deletes_the_file_install_created(repo):
    assert main(["install"]) == 0
    assert main(["uninstall"]) == 0
    assert not (repo / ".gitattributes").exists()


def test_uninstall_global(repo, isolated):
    assert main(["install", "--global"]) == 0
    assert main(["uninstall", "--global"]) == 0
    assert "relock" not in isolated.read_text()
    assert not (repo / ".gitattributes").exists()


def test_uninstall_with_nothing_installed(repo, capsys):
    (repo / ".gitattributes").write_text("uv.lock  merge=relock\n")  # not a line install writes
    assert main(["uninstall"]) == 0
    assert capsys.readouterr().out == "Nothing to remove.\n"
    assert (repo / ".gitattributes").read_text() == "uv.lock  merge=relock\n"


RELOCK = Path(sys.executable).with_name("relock")


def test_status_when_everything_is_set_up(repo, bin_dir, capsys):
    commit(repo, {"uv.lock": "", "app/pixi.lock": ""}, "Lockfiles")
    assert main(["install"]) == 0
    before = (repo / ".gitattributes").read_bytes(), config(repo)
    capsys.readouterr()
    assert main(["status"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        f"Driver: {RELOCK} (local git config)",
        f"app/pixi.lock: merge=relock, pixi at {bin_dir / 'pixi'}",
        f"uv.lock: merge=relock, uv at {bin_dir / 'uv'}",
    ]
    assert ((repo / ".gitattributes").read_bytes(), config(repo)) == before


def test_status_in_a_clone_without_the_driver(repo, tmp_path, monkeypatch, capsys):
    assert main(["install"]) == 0
    commit(repo, {"uv.lock": ""}, "Lockfile")
    git(tmp_path, "clone", "-q", str(repo), str(tmp_path / "clone"))
    monkeypatch.chdir(tmp_path / "clone")
    capsys.readouterr()
    assert main(["status"]) == 1
    assert capsys.readouterr().out.splitlines()[0] == (
        "Driver: not set up in this clone, so git merges lockfiles as text; run `relock install`"
    )


def test_status_reports_what_is_missing(repo, bin_dir, capsys):
    (bin_dir / "poetry").unlink()
    assert main(["install", "--global"]) == 0
    commit(repo, {"uv.lock": "", "poetry.lock": "", "pixi.lock": ""}, "Lockfiles")
    (bin_dir / "pixi").unlink()
    capsys.readouterr()
    assert main(["status"]) == 1
    assert capsys.readouterr().out.splitlines() == [
        f"Driver: {RELOCK} (global git config)",
        "pixi.lock: pixi is not on PATH",
        "poetry.lock: its merge attribute is unspecified, not relock",
        f"uv.lock: merge=relock, uv at {bin_dir / 'uv'}",
    ]


@pytest.mark.parametrize("command", ["/missing/relock merge-driver -- %O %A %B %P", "'unbalanced"])
def test_status_with_a_driver_that_cannot_run(repo, capsys, command):
    git(repo, "config", "merge.relock.driver", command)
    assert main(["status"]) == 1
    output = capsys.readouterr().out.splitlines()
    assert output == [
        f"Driver: `{command}` (local git config) cannot run; run `relock install`",
        "No uv.lock, poetry.lock or pixi.lock is tracked here.",
    ]


@pytest.fixture
def merging(repo, monkeypatch):
    """The state git leaves for the driver in `git merge feature`: the three versions of uv.lock
    in temporary files, and GITHEAD_<commit> for the other side. Returns the driver's arguments."""
    commit(repo, {"pyproject.toml": pyproject("a"), "uv.lock": lockfile({"a": "1"})}, "Base")
    git(repo, "switch", "-q", "-c", "feature")
    commit(
        repo,
        {"pyproject.toml": pyproject("b", "a"), "uv.lock": lockfile({"a": "1", "b": "1"})},
        "B",
    )
    git(repo, "switch", "-q", "main")
    commit(
        repo,
        {"pyproject.toml": pyproject("a", "c"), "uv.lock": lockfile({"a": "1", "c": "1.0"})},
        "C",
    )
    theirs = git(repo, "rev-parse", "feature").stdout.strip()
    monkeypatch.setenv(f"GITHEAD_{theirs}", "feature")
    for name, revision in (("base", "main~1"), ("ours", "main"), ("theirs", "feature")):
        (repo / f".merge_file_{name}").write_text(git(repo, "show", f"{revision}:uv.lock").stdout)
    return ["merge-driver", "--", ".merge_file_base", ".merge_file_ours", ".merge_file_theirs"]


def test_driver_resolves_in_place(repo, merging, calls):
    assert main([*merging, "uv.lock"]) == 0
    assert (repo / ".merge_file_ours").read_text() == lockfile({"a": "1", "b": "1", "c": "1.0"})
    assert (repo / "uv.lock").read_text() == lockfile({"a": "1", "c": "1.0"})  # git writes it
    assert len(calls()) == 1


def driver_fails(repo, argv, capsys):
    assert main(argv) == 1
    assert "<<<<<<< ours\n" in (repo / ".merge_file_ours").read_text()
    return capsys.readouterr().err


@pytest.mark.parametrize(
    ("path", "message"),
    [
        ("Pipfile.lock", "relock cannot lock Pipfile.lock; it handles uv.lock, poetry.lock"),
        ("../uv.lock", "the path must be relative to the top of the repository"),
        ("/tmp/uv.lock", "the path must be relative to the top of the repository"),
        ("sub/uv.lock", "cannot match the lockfile versions to the commits being merged"),
    ],
)
def test_driver_refuses_what_it_cannot_lock(repo, merging, calls, capsys, path, message):
    assert message in driver_fails(repo, [*merging, path], capsys)
    assert calls() == []


def test_driver_checks_the_base_version_too(repo, merging, calls, capsys):
    (repo / ".merge_file_base").write_text(lockfile({"z": "9"}))
    error = driver_fails(repo, [*merging, "uv.lock"], capsys)
    assert "cannot match the lockfile versions to the commits being merged" in error
    assert calls() == []


def test_driver_outside_a_merge(repo, merging, calls, monkeypatch, capsys):
    for name in [name for name in os.environ if name.startswith("GITHEAD_")]:
        monkeypatch.delenv(name)
    error = driver_fails(repo, [*merging, "uv.lock"], capsys)
    assert "only conflicts in `git merge`, `git pull` and `git rebase` are resolved" in error
    assert calls() == []


@pytest.mark.parametrize(
    ("state", "text"),
    [("rebase-merge/done", "merge -C {} feature\n"), ("REBASE_HEAD", "--output={}\n")],
)
def test_driver_only_takes_picked_commits_from_a_rebase(
    repo, merging, calls, monkeypatch, capsys, state, text
):
    for name in [name for name in os.environ if name.startswith("GITHEAD_")]:
        monkeypatch.delenv(name)
    path = repo / ".git" / state
    path.parent.mkdir(exist_ok=True)
    path.write_text(text.format(git(repo, "rev-parse", "feature").stdout.strip()))
    error = driver_fails(repo, [*merging, "uv.lock"], capsys)
    assert "only conflicts in `git merge`, `git pull` and `git rebase` are resolved" in error
    assert calls() == []


def test_driver_ignores_another_commit(repo, merging, calls, monkeypatch, capsys):
    for name in [name for name in os.environ if name.startswith("GITHEAD_")]:
        monkeypatch.delenv(name)
    monkeypatch.setenv(f"GITHEAD_{git(repo, 'rev-parse', 'main~1').stdout.strip()}", "old")
    error = driver_fails(repo, [*merging, "uv.lock"], capsys)
    assert "cannot match the lockfile versions to the commits being merged" in error
    assert calls() == []


def test_lock_timeout_stops_the_tool(repo, merging, calls, monkeypatch, capsys):
    monkeypatch.setattr(relock.driver, "LOCK_TIMEOUT", 1)
    monkeypatch.setenv("FAKE_HANG", "60")
    start = time.monotonic()
    error = driver_fails(repo, [*merging, "uv.lock"], capsys)
    assert time.monotonic() - start < 15
    assert "relock: uv.lock: uv lock did not finish within 1 seconds" in error
    assert not list(Path(tempfile.gettempdir()).glob("relock-*"))


def test_tools_in_relative_path_entries_are_never_run(repo, merging, bin_dir, monkeypatch, capsys):
    planted = repo / "uv"
    planted.write_text(f"#!/bin/sh\ntouch '{repo / 'planted-ran'}'\n")
    planted.chmod(0o755)
    (bin_dir / "uv").unlink()
    monkeypatch.setenv("PATH", os.pathsep.join([".", "", os.environ["PATH"]]))
    assert "uv was not found on PATH" in driver_fails(repo, [*merging, "uv.lock"], capsys)
    assert not (repo / "planted-ran").exists()
