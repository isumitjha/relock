"""Real merges in throwaway repositories, with relock installed as the merge driver."""

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest
from conftest import GIT, commit, diverge, git, lockfile, pyproject, write

from relock.cli import main

REAL_UV = shutil.which("uv")

BASE = {"pyproject.toml": pyproject("a"), "uv.lock": lockfile({"a": "1.0"})}
# The other branch adds b before a and upgrades a; this one adds c after a. The manifests merge
# cleanly and the lockfiles conflict.
THEIRS = {"pyproject.toml": pyproject("b", "a"), "uv.lock": lockfile({"a": "2.0", "b": "1.0"})}
OURS = {"pyproject.toml": pyproject("a", "c"), "uv.lock": lockfile({"a": "1.0", "c": "1.0"})}


def merge(repo, *args, branch="feature"):
    command = [GIT, "-C", str(repo), "merge", "--no-edit", *args, branch]
    # Input from a pipe, so the stand-in only sees /dev/null if the driver gives it that.
    return subprocess.run(command, check=False, capture_output=True, text=True, input="")


def scratch_folders():
    return list(Path(tempfile.gettempdir()).glob("relock-*"))


def conflicted(repo):
    return git(repo, "diff", "--name-only", "--diff-filter=U").stdout.split()


def has_markers(path):
    text = Path(path).read_text()
    return "<<<<<<< ours\n" in text and "=======\n" in text and ">>>>>>> theirs\n" in text


@pytest.fixture
def installed(repo):
    commit(repo, {"README.md": "demo\n"}, "Initial commit")
    assert main(["install"]) == 0
    git(repo, "add", ".gitattributes")
    git(repo, "commit", "-q", "-m", "Use relock")
    return repo


def test_merge_locks_again_from_the_other_branch(installed, calls, monkeypatch):
    diverge(installed, BASE, OURS, THEIRS)
    result = merge(installed)
    assert result.returncode == 0, result.stderr
    assert "relock: uv.lock: locked again with `uv lock`" in result.stderr
    # a and b keep the other branch's versions; c is new to its lockfile and resolves as before.
    assert (installed / "uv.lock").read_text() == lockfile({"a": "2.0", "b": "1.0", "c": "1.0"})
    assert git(installed, "status", "--porcelain").stdout == ""
    assert git(installed, "rev-parse", "--verify", "--quiet", "HEAD^2").returncode == 0
    [call] = calls()
    assert call["args"] == ["lock"]
    assert call["lockfile"] == THEIRS["uv.lock"]
    assert call["files"]["pyproject.toml"] == pyproject("b", "a", "c")
    assert call["stdin_is_devnull"]
    # A scratch folder outside the repository, which is gone afterwards.
    scratch = Path(tempfile.gettempdir()).resolve()
    assert Path(call["cwd"]).resolve().parent.parent == scratch
    assert Path(call["project"]).resolve() == Path(call["cwd"]).resolve()
    assert not scratch_folders()


def test_git_pull_locks_again(installed, tmp_path):
    diverge(installed, BASE, OURS, THEIRS)
    other = tmp_path / "other"
    git(tmp_path, "clone", "-q", "--branch", "feature", str(installed), str(other))
    result = git(installed, "pull", "--no-rebase", "--no-edit", str(other), "feature", check=False)
    assert result.returncode == 0, result.stderr
    assert (installed / "uv.lock").read_text() == lockfile({"a": "2.0", "b": "1.0", "c": "1.0"})


def test_lockfiles_both_branches_added(installed, calls):
    diverge(
        installed,
        {"pyproject.toml": pyproject("a")},
        {"pyproject.toml": pyproject("a", "c"), "uv.lock": lockfile({"a": "1.0", "c": "1.0"})},
        {"pyproject.toml": pyproject("b", "a"), "uv.lock": lockfile({"a": "1.0", "b": "1.0"})},
    )
    result = merge(installed)
    assert result.returncode == 0, result.stderr
    assert (installed / "uv.lock").read_text() == lockfile({"a": "1.0", "b": "1.0", "c": "1.0"})


def test_a_manifest_changed_and_deleted_leaves_the_conflict(installed, calls):
    member = "packages/p1/pyproject.toml"
    diverge(
        installed,
        {**BASE, member: pyproject("x")},
        {**OURS, member: pyproject("x", "y")},
        {**THEIRS, member: None},
    )
    result = merge(installed)
    assert result.returncode == 1
    assert f"relock: uv.lock: {member} has conflicting changes" in result.stderr
    assert calls() == []


@pytest.mark.parametrize(
    ("ours", "fresh", "lost"),
    [
        # A version bump made only in this branch's lockfile, which theirs does not have.
        ({"pyproject.toml": pyproject("a"), "uv.lock": lockfile({"a": "2.0"})}, "1.0", "a"),
        # A package this branch added, which locking from theirs would resolve to another version.
        (OURS, "3.0", "c"),
    ],
)
def test_a_version_change_locking_again_would_undo_leaves_the_conflict(
    installed, calls, monkeypatch, ours, fresh, lost
):
    theirs = {"pyproject.toml": pyproject("b", "a"), "uv.lock": lockfile({"a": "1.0", "b": "1.0"})}
    diverge(installed, BASE, ours, theirs)
    monkeypatch.setenv("FAKE_VERSION", fresh)
    result = merge(installed)
    assert result.returncode == 1
    message = f"relock: uv.lock: locking again would undo a version change one side made: {lost}"
    assert message in result.stderr
    assert conflicted(installed) == ["uv.lock"]
    assert len(calls()) == 1


def test_paths_in_messages_are_printable(installed):
    folder = "a\x1b]0;X\x07"
    files = [
        {f"{folder}/{name}": text for name, text in side.items()} for side in (BASE, OURS, THEIRS)
    ]
    diverge(installed, *files)
    result = merge(installed)
    assert result.returncode == 0, result.stderr
    assert "relock: a]0;X/uv.lock: locked again" in result.stderr
    assert "\x1b" not in result.stderr and "\x07" not in result.stderr


def test_conflicting_manifests_leave_the_lockfile_conflicted(installed, calls):
    diverge(
        installed,
        BASE,
        {"pyproject.toml": pyproject("a", "c"), "uv.lock": lockfile({"a": "1.0", "c": "1.0"})},
        {"pyproject.toml": pyproject("a", "b"), "uv.lock": lockfile({"a": "1.0", "b": "1.0"})},
    )
    result = merge(installed)
    assert result.returncode == 1
    assert "relock: uv.lock: pyproject.toml has conflicting changes" in result.stderr
    assert "Resolve the manifests and `git add` them, then run `relock resolve`." in result.stderr
    assert conflicted(installed) == ["pyproject.toml", "uv.lock"]
    assert has_markers(installed / "uv.lock")
    assert calls() == []


CONFLICTING = (
    {"pyproject.toml": pyproject("a", "c"), "uv.lock": lockfile({"a": "1.0", "c": "1.0"})},
    {"pyproject.toml": pyproject("a", "b"), "uv.lock": lockfile({"a": "2.0", "b": "1.0"})},
)


def test_resolve_finishes_what_the_driver_left(installed, calls, capsys):
    diverge(installed, BASE, *CONFLICTING)
    assert merge(installed).returncode == 1
    write(installed, {"pyproject.toml": pyproject("a", "b", "c")})
    git(installed, "add", "pyproject.toml")
    assert main(["resolve"]) == 0
    assert capsys.readouterr().out.endswith("uv.lock: locked again with `uv lock` and staged\n")
    assert (installed / "uv.lock").read_text() == lockfile({"a": "2.0", "b": "1.0", "c": "1.0"})
    [call] = calls()
    assert Path(call["cwd"]) == installed.resolve()
    assert call["lockfile"] == CONFLICTING[1]["uv.lock"]
    assert conflicted(installed) == []
    git(installed, "commit", "-q", "--no-edit")
    assert main(["resolve"]) == 0
    assert capsys.readouterr().out == "No conflicted lockfiles.\n"


def test_resolve_waits_for_the_manifests(installed, calls, capsys):
    diverge(installed, BASE, *CONFLICTING)
    merge(installed)
    before = (installed / "uv.lock").read_text()
    assert main(["resolve"]) == 1
    assert "relock: uv.lock: first resolve and `git add` pyproject.toml" in capsys.readouterr().err
    assert (installed / "uv.lock").read_text() == before
    assert calls() == []


def test_resolve_puts_the_file_back_when_locking_fails(installed, calls, monkeypatch, capsys):
    diverge(installed, BASE, *CONFLICTING)
    merge(installed)
    git(installed, "checkout", "--ours", "--", "pyproject.toml")
    git(installed, "add", "pyproject.toml")
    before = (installed / "uv.lock").read_text()
    monkeypatch.setenv("FAKE_FAIL", "b")
    assert main(["resolve"]) == 1
    assert "relock: uv.lock: `uv lock` failed:" in capsys.readouterr().err
    assert (installed / "uv.lock").read_text() == before
    assert conflicted(installed) == ["uv.lock"]


def test_resolve_keeps_version_changes_too(installed, calls, monkeypatch, capsys):
    diverge(installed, BASE, *CONFLICTING)
    merge(installed)
    write(installed, {"pyproject.toml": pyproject("a", "b", "c")})
    git(installed, "add", "pyproject.toml")
    before = (installed / "uv.lock").read_text()
    monkeypatch.setenv("FAKE_VERSION", "3.0")  # c would no longer be at this branch's 1.0
    assert main(["resolve"]) == 1
    message = "relock: uv.lock: locking again would undo a version change one side made: c"
    assert message in capsys.readouterr().err
    assert (installed / "uv.lock").read_text() == before
    assert conflicted(installed) == ["uv.lock"]


def test_resolve_after_a_cherry_pick(installed, calls):
    diverge(installed, BASE, OURS, THEIRS)
    assert git(installed, "cherry-pick", "feature", check=False).returncode != 0
    assert main(["resolve"]) == 0
    assert (installed / "uv.lock").read_text() == lockfile({"a": "2.0", "b": "1.0", "c": "1.0"})
    git(installed, "-c", "core.editor=true", "cherry-pick", "--continue")


@pytest.mark.parametrize("side", ["ours", "theirs"])
def test_resolve_leaves_a_deleted_lockfile_to_you(installed, calls, capsys, side):
    deleted = {"uv.lock": None}
    diverge(
        installed, BASE, deleted if side == "ours" else OURS, THEIRS if side == "ours" else deleted
    )
    merge(installed)
    assert main(["resolve"]) == 1
    assert "relock: uv.lock: one side deleted it" in capsys.readouterr().err
    assert conflicted(installed) == ["uv.lock"]
    assert calls() == []


def test_resolve_leaves_a_symlinked_lockfile_alone(installed, calls, tmp_path, capsys):
    target = tmp_path / "outside.lock"
    target.write_text("outside\n")
    commit(installed, BASE, "Base")
    git(installed, "switch", "-q", "-c", "feature")
    (installed / "uv.lock").unlink()
    (installed / "uv.lock").symlink_to(target)
    commit(installed, {}, "Theirs")
    git(installed, "switch", "-q", "main")
    commit(installed, OURS, "Ours")
    merge(installed)
    assert main(["resolve"]) == 1
    assert "relock: uv.lock: it is a symbolic link" in capsys.readouterr().err
    assert target.read_text() == "outside\n"
    assert calls() == []


def test_failed_lock_leaves_conflict_markers(installed, calls, monkeypatch):
    diverge(installed, BASE, OURS, THEIRS)
    monkeypatch.setenv("FAKE_FAIL", "b")
    result = merge(installed)
    assert result.returncode == 1
    assert "relock: uv.lock: `uv lock` failed:\nerror: [31mno solution[0m for b" in result.stderr
    assert "\x1b" not in result.stderr
    assert conflicted(installed) == ["uv.lock"]
    assert "uv.lock" in conflicted(installed)
    assert len(calls()) == 1


def test_missing_tool_leaves_conflict_markers(installed, bin_dir):
    diverge(installed, BASE, OURS, THEIRS)
    (bin_dir / "uv").unlink()
    result = merge(installed)
    assert result.returncode == 1
    assert "relock: uv.lock: uv was not found on PATH" in result.stderr
    assert "uv.lock" in conflicted(installed)


@pytest.mark.parametrize("backend", ["--merge", "--apply"])
def test_rebase_locks_again_for_each_replayed_commit(installed, calls, backend):
    diverge(installed, BASE, OURS, THEIRS)
    git(installed, "switch", "-q", "feature")
    commit(installed, {"uv.lock": lockfile({"a": "2.0", "b": "1.5"})}, "Upgrade b")
    result = git(installed, "rebase", backend, "main", check=False)
    assert result.returncode == 0, result.stderr
    # Each replayed commit starts from its own lockfile: the first adds b, the second upgrades it.
    assert [call["lockfile"] for call in calls()] == [
        THEIRS["uv.lock"],
        lockfile({"a": "2.0", "b": "1.5"}),
    ]
    assert (installed / "uv.lock").read_text() == lockfile({"a": "2.0", "b": "1.5", "c": "1.0"})
    assert git(installed, "log", "--format=%s", "main..feature").stdout == "Upgrade b\nTheirs\n"


def test_git_pull_rebase_keeps_upstream_version_changes(installed, tmp_path):
    diverge(installed, BASE, OURS, THEIRS)
    other = tmp_path / "other"
    git(tmp_path, "clone", "-q", "--branch", "feature", str(installed), str(other))
    result = git(installed, "pull", "--rebase", str(other), "feature", check=False)
    # The replayed commit is this branch's, and its lockfile, where locking starts, still has
    # a at 1.0. Locking again would undo the upgrade to 2.0 upstream, so the conflict stays.
    assert result.returncode != 0
    message = "relock: uv.lock: locking again would undo a version change one side made: a"
    assert message in result.stderr
    assert "uv.lock" in conflicted(installed)


def test_cherry_pick_is_left_conflicted(installed, calls):
    diverge(installed, BASE, OURS, THEIRS)
    result = git(installed, "cherry-pick", "feature", check=False)
    assert result.returncode != 0
    assert "resolved, not in a cherry-pick" in result.stderr
    assert "uv.lock" in conflicted(installed)
    assert calls() == []


def test_merges_with_more_than_one_merge_base_are_left_conflicted(installed, calls):
    commit(installed, BASE, "Base")
    git(installed, "switch", "-q", "-c", "feature")
    commit(installed, {"uv.lock": lockfile({"a": "1.1"})}, "Feature 1")
    git(installed, "switch", "-q", "main")
    commit(installed, {"README.md": "main\n"}, "Main 1")
    # Cross the histories: each branch merges the other's first commit.
    git(installed, "merge", "-q", "--no-edit", "feature~0")
    git(installed, "switch", "-q", "feature")
    git(installed, "merge", "-q", "--no-edit", "main~1")
    commit(installed, {"uv.lock": lockfile({"a": "1.2"})}, "Feature 2")
    git(installed, "switch", "-q", "main")
    commit(installed, {"uv.lock": lockfile({"a": "1.3"})}, "Main 2")
    result = merge(installed)
    assert result.returncode == 1
    assert "relock: uv.lock: the branches have more than one merge base" in result.stderr
    assert "cannot match" not in result.stderr
    assert calls() == []


def test_manifests_below_and_settings_above_come_from_the_merge(installed, calls):
    def app(dependencies, versions, member):
        return {
            "app/pyproject.toml": pyproject(*dependencies),
            "app/uv.lock": lockfile(versions),
            "app/packages/p1/pyproject.toml": pyproject(member),
        }

    diverge(
        installed,
        {"pyproject.toml": pyproject("tool"), "docs/uv.toml": "", **app(["a"], {"a": "1"}, "x")},
        {**app(["a", "c"], {"a": "1", "c": "1.0"}, "x"), "docs/uv.toml": "ours = true\n"},
        # Settings the other branch adds above the lockfile's folder count too.
        {
            **app(["b", "a"], {"a": "1", "b": "1"}, "y"),
            "uv.toml": "theirs = true\n",
            "docs/uv.toml": "x\n",
        },
    )
    result = merge(installed)
    # docs/ is neither the lockfile's folder nor above it, so its conflict does not matter.
    assert conflicted(installed) == ["docs/uv.toml"]
    assert "relock: app/uv.lock: locked again" in result.stderr
    [call] = calls()
    assert call["files"] == {
        "packages/p1/pyproject.toml": pyproject("y"),
        "pyproject.toml": pyproject("b", "a", "c"),
        "uv.lock": lockfile({"a": "1", "b": "1"}),
    }
    assert call["settings"] == "theirs = true\n"
    assert Path(call["settings_folder"]).resolve() == Path(call["cwd"]).resolve().parent
    assert (installed / "app" / "uv.lock").read_text() == lockfile({"a": "1", "b": "1", "c": "1.0"})


def test_settings_the_other_branch_deleted_are_not_read_from_the_working_tree(installed, calls):
    diverge(
        installed,
        {**BASE, "uv.toml": "exclude-newer = 2025\n"},
        {**OURS, "uv.toml": "exclude-newer = 2025\n"},
        {**THEIRS, "uv.toml": None},
    )
    assert merge(installed).returncode == 0
    [call] = calls()
    assert call["settings"] is None
    assert git(installed, "status", "--porcelain").stdout == ""


def test_a_conflict_in_a_parent_folder_manifest_leaves_the_conflict(installed, calls):
    def app(dependencies, versions):
        return {"app/pyproject.toml": pyproject(*dependencies), "app/uv.lock": lockfile(versions)}

    diverge(
        installed,
        {"pyproject.toml": pyproject("tool"), **app(["a"], {"a": "1"})},
        {"pyproject.toml": pyproject("tool", "ours"), **app(["a", "c"], {"c": "1"})},
        {"pyproject.toml": pyproject("tool", "theirs"), **app(["b", "a"], {"b": "1"})},
    )
    result = merge(installed)
    assert "relock: app/uv.lock: pyproject.toml has conflicting changes" in result.stderr
    assert conflicted(installed) == ["app/uv.lock", "pyproject.toml"]
    assert calls() == []


def test_a_symlinked_manifest_leaves_the_conflict(installed, calls):
    commit(installed, {**BASE, "config/uv.toml": ""}, "Base")
    git(installed, "switch", "-q", "-c", "feature")
    (installed / "uv.toml").symlink_to("config/uv.toml")
    commit(installed, THEIRS, "Theirs")
    git(installed, "switch", "-q", "main")
    commit(installed, OURS, "Ours")
    result = merge(installed)
    assert result.returncode == 1
    assert "relock: uv.lock: uv.toml is a symbolic link" in result.stderr
    assert calls() == []


def test_a_lockfile_without_its_manifest_leaves_the_conflict(installed, calls):
    diverge(
        installed,
        {"pyproject.toml": pyproject("a"), "app/uv.lock": lockfile({"a": "1"})},
        {"app/uv.lock": lockfile({"a": "2"})},
        {"app/uv.lock": lockfile({"a": "3"})},
    )
    result = merge(installed)
    assert "relock: app/uv.lock: there is no pyproject.toml next to it" in result.stderr
    assert calls() == []
    assert not (installed / "uv.lock").exists()


def test_manifests_merge_as_git_merge_merges_them(installed, calls):
    # Repeated lines that the default diff of `git merge-file` lines up differently from the
    # histogram diff of `git merge`: only git merge sees a conflict here.
    diverge(
        installed,
        {"pyproject.toml": pyproject("x", "a", "x", "x", "a"), "uv.lock": lockfile({"a": "1"})},
        {
            "pyproject.toml": pyproject("a", "b", "x", "a", "x", "a"),
            "uv.lock": lockfile({"b": "1"}),
        },
        {"pyproject.toml": pyproject("x", "a", "x", "x"), "uv.lock": lockfile({"x": "1"})},
    )
    result = merge(installed)
    assert conflicted(installed) == ["pyproject.toml", "uv.lock"]
    assert "relock: uv.lock: pyproject.toml has conflicting changes" in result.stderr
    assert calls() == []


@pytest.mark.parametrize(
    ("tool", "manifest", "poetry", "args"),
    [
        ("poetry", "pyproject.toml", "2.1.0", ["lock", "--no-interaction"]),
        ("poetry", "pyproject.toml", "1.8.3", ["lock", "--no-update", "--no-interaction"]),
        ("pixi", "pixi.toml", None, ["lock"]),
    ],
)
def test_poetry_and_pixi(installed, calls, monkeypatch, tool, manifest, poetry, args):
    if poetry:
        monkeypatch.setenv("FAKE_POETRY", poetry)

    def files(dependencies, versions):
        if tool == "pixi":
            text = "[workspace]\nname = 'demo'\n\n[dependencies]\n"
            text += "".join(f'{name} = "*"\n' for name in dependencies)
        else:
            text = pyproject(*dependencies)
        return {manifest: text, f"{tool}.lock": lockfile(versions, tool)}

    diverge(
        installed,
        files(["a"], {"a": "1.0"}),
        files(["a", "c"], {"a": "1.0", "c": "1.0"}),
        files(["b", "a"], {"a": "2.0", "b": "1.0"}),
    )
    result = merge(installed)
    assert result.returncode == 0, result.stderr
    lock = installed / f"{tool}.lock"
    assert lock.read_text() == lockfile({"a": "2.0", "b": "1.0", "c": "1.0"}, tool)
    assert [call["args"] for call in calls() if call["args"] != ["--version"]] == [args]
    # Poetry can install a project's plugins wherever it runs, so never in the working tree.
    assert all(Path(call["cwd"]).resolve() != installed.resolve() for call in calls())


def test_git_repository_variables_are_not_passed_to_the_lock_tool(installed, calls, tmp_path):
    diverge(installed, BASE, OURS, THEIRS)
    git_dir, work_tree = f"--git-dir={installed / '.git'}", f"--work-tree={installed}"
    result = subprocess.run(
        [GIT, git_dir, work_tree, "merge", "--no-edit", "feature"],
        check=False,
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    [call] = calls()
    assert "GIT_DIR" not in call["git_env"] and "GIT_WORK_TREE" not in call["git_env"]


LIBRARY = '[project]\nname = "{}"\nversion = "1.0"\n\n[build-system]\nrequires = ["hatchling"]\nbuild-backend = "hatchling.build"\n'
SOURCES = "".join(f'{name} = {{ path = "libs/{name}" }}\n' for name in ("alpha", "beta", "core"))


def test_real_uv_locks_the_merged_manifest(installed, bin_dir, tmp_path, monkeypatch):
    """Local path dependencies with static metadata, so uv needs no network."""
    monkeypatch.setenv("UV_OFFLINE", "1")
    monkeypatch.setenv("UV_CACHE_DIR", str(tmp_path / "uv-cache"))
    monkeypatch.delenv("CONDA_PREFIX", raising=False)
    monkeypatch.delenv("VIRTUAL_ENV", raising=False)
    monkeypatch.setenv("UV_PYTHON", sys.executable)  # PATH holds only the stand-ins and relock
    probe = tmp_path / "probe"
    write(probe, {"pyproject.toml": '[project]\nname = "probe"\nversion = "0"\n'})
    lock = subprocess.run([REAL_UV or "uv", "lock"], check=False, cwd=probe, capture_output=True)
    if not REAL_UV or lock.returncode:
        pytest.skip("needs uv that can lock offline")
    uv = bin_dir / "uv"
    uv.unlink()
    uv.symlink_to(REAL_UV)

    def locked(message, *dependencies):
        manifest = pyproject(*dependencies).replace(
            "dependencies", 'requires-python = ">=3.13"\ndependencies'
        )
        write(installed, {"pyproject.toml": f"{manifest}\n[tool.uv.sources]\n{SOURCES}"})
        subprocess.run([uv, "lock"], cwd=installed, check=True, capture_output=True)
        commit(installed, {}, message)

    write(
        installed,
        {f"libs/{name}/pyproject.toml": LIBRARY.format(name) for name in ("alpha", "beta", "core")},
    )
    locked("Base", "core")
    git(installed, "switch", "-q", "-c", "feature")
    locked("Theirs", "beta", "core")
    git(installed, "switch", "-q", "main")
    locked("Ours", "core", "alpha")
    result = merge(installed)
    assert result.returncode == 0, result.stderr
    check = subprocess.run(
        [uv, "lock", "--check"], check=False, cwd=installed, capture_output=True, text=True
    )
    assert check.returncode == 0, check.stderr
    text = (installed / "uv.lock").read_text()
    assert all(f'name = "{name}"' in text for name in ("alpha", "beta", "core"))
