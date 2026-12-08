"""The merge driver: lock again from the other side's lockfile and the merged manifests."""

import os
import posixpath
import re
import shutil
import sys
import tempfile
import tomllib
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from relock.process import RelockError, find, git, git_process, printable, run

LOCK_TIMEOUT = 300  # seconds
COMMIT = r"[0-9a-f]{40}(?:[0-9a-f]{24})?"
PICK = re.compile(rf"(?:p|pick|r|reword|e|edit|s|squash|f|fixup) +(?:-[cC] +)?({COMMIT})\b")


@dataclass(frozen=True)
class Tool:
    program: str
    manifests: tuple[str, ...]  # files, in the lockfile's folder or below, that the lock depends on
    toml: bool = True  # a TOML lockfile with a [[package]] table per package; pixi.lock is YAML


TOOLS = {
    "uv.lock": Tool("uv", ("pyproject.toml", "uv.toml")),
    "poetry.lock": Tool("poetry", ("pyproject.toml", "poetry.toml")),
    "pixi.lock": Tool("pixi", ("pixi.toml", "pyproject.toml"), toml=False),
}
# Variables that tie git to this repository. A lock tool that runs git, for a git dependency or
# a version taken from tags, must not have them, or its git would work on this repository.
REPOSITORY_VARIABLES = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_COMMON_DIR",
)


def lock_command(program: str, executable: str, folder: Path) -> list[str]:
    """The command that locks again and keeps every locked version the manifests still allow."""
    if program == "poetry":
        # Poetry 2 keeps locked versions unless asked to regenerate; Poetry 1 needs --no-update.
        # In `folder`, as Poetry 2 can install the plugins of the project it runs in.
        output = run([executable, "--version"], cwd=folder, timeout=60).stdout.decode(
            errors="replace"
        )
        major = re.search(r"version (\d+)\.", output)
        if major and int(major[1]) < 2:
            return [executable, "lock", "--no-update", "--no-interaction"]
        return [executable, "lock", "--no-interaction"]
    return [executable, "lock"]


def versions(lockfile: bytes) -> dict[str, frozenset[str]]:
    """{package: its versions} in a uv.lock or poetry.lock; uv can lock several per package."""
    try:
        packages = tomllib.loads(lockfile.decode()).get("package", [])
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise RelockError(f"cannot read the package versions in a lockfile: {exc}") from exc
    found: dict[str, set[str]] = {}
    for package in packages:
        found.setdefault(package.get("name", ""), set()).add(package.get("version", ""))
    return {name: frozenset(versions) for name, versions in found.items()}


def lost_changes(base: bytes, ours: bytes, theirs: bytes, result: bytes) -> list[str]:
    """Packages whose version one side changed, or added or removed, but that the result does
    not have at that side's version. Locking starts from one side's lockfile, so a change that
    only the other side's lockfile holds, such as a version bump, can get lost."""
    sides = [versions(lockfile) for lockfile in (base, ours, theirs, result)]
    lost = []
    for name in sorted(set().union(*sides)):
        before, *changed, after = (side.get(name, frozenset()) for side in sides)
        if any(version != before and version != after for version in changed):
            lost.append(name)
    return lost


def keep_changes(tool: Tool, base: bytes, ours: bytes, theirs: bytes, result: bytes) -> None:
    if tool.toml and (lost := lost_changes(base, ours, theirs, result)):
        names = ", ".join(lost)
        raise RelockError(f"locking again would undo a version change one side made: {names}")


def blob(commit: str | None, path: str) -> str | None:
    if commit is None:
        return None
    return (
        git(".", "rev-parse", "--verify", "--quiet", f"{commit}:{path}", ok=(0, 1)).strip() or None
    )


def rebased_commit() -> str | None:
    """The commit a rebase is replaying: the last line of rebase-merge/done names it, or
    REBASE_HEAD with --apply. A `merge` line of `rebase -r` names the old merge, not a side."""
    done, head = git(
        ".", "rev-parse", "--git-path", "rebase-merge/done", "--git-path", "REBASE_HEAD"
    ).splitlines()
    if os.path.isfile(done):
        lines = Path(done).read_text(encoding="utf-8", errors="replace").splitlines()
        match = PICK.match(lines[-1]) if lines else None
        return match[1] if match else None
    if os.path.isfile(head):
        match = re.fullmatch(
            COMMIT, Path(head).read_text(encoding="utf-8", errors="replace").strip()
        )
        return match[0] if match else None
    return None


def merged_commits(
    path: str, base_file: str, ours_file: str, theirs_file: str
) -> tuple[str | None, str, str]:
    """The merge base (None if there is none), our commit and theirs. During `git merge`, git
    names the other side in a GITHEAD_<commit> variable. A rebase replays one commit at a time
    onto HEAD, with the commit's parent as the base. Each candidate must have exactly the
    lockfile versions that git passed in, so a stale variable or another operation never
    matches."""
    base_oid, ours_oid, theirs_oid = git(
        ".", "hash-object", "--no-filters", "--", base_file, ours_file, theirs_file
    ).split()
    ours = git(".", "rev-parse", "--verify", "HEAD^{commit}").strip()
    candidates = [
        (match[1], git(".", "merge-base", "--all", ours, match[1], ok=(0, 1)).split())
        for name in os.environ
        if (match := re.fullmatch(rf"GITHEAD_({COMMIT})", name))
    ]
    if rebased := rebased_commit():
        parent = git(".", "rev-parse", "--verify", "--quiet", f"{rebased}^", ok=(0, 1)).split()
        candidates.append((rebased, parent))
    if not candidates:
        raise RelockError(
            "only conflicts in `git merge`, `git pull` and `git rebase` are resolved, not in a "
            "cherry-pick"
        )
    for theirs, bases in candidates:
        # Also true when git merges those bases first, with the same variable set.
        if len(bases) > 1:
            raise RelockError("the branches have more than one merge base")
        if blob(ours, path) == ours_oid and blob(theirs, path) == theirs_oid:
            base = bases[0] if bases else None
            found = blob(base, path)
            if found == base_oid or (found is None and os.path.getsize(base_file) == 0):
                return base, ours, theirs
    raise RelockError("cannot match the lockfile versions to the commits being merged")


def manifests(commit: str | None, folder: str, names: tuple[str, ...]) -> dict[str, str]:
    """{path: blob} of the manifest files a lock tool reads for a lockfile in `folder` at
    `commit`: those in the folder or below, and those directly in each parent folder, where the
    tools look for settings."""
    if commit is None:
        return {}
    parts = folder.split("/") if folder else []
    parents = {"/".join(parts[:i]) for i in range(len(parts))}
    prefix = f"{folder}/" if folder else ""
    found = {}
    for entry in git(".", "ls-tree", "-r", "-z", "--full-tree", commit).split("\0"):
        if not entry:
            continue
        info, path = entry.split("\t", 1)
        mode, _, oid = info.split()
        if posixpath.basename(path) not in names:
            continue
        if not path.startswith(prefix) and posixpath.dirname(path) not in parents:
            continue
        # Its target could be anywhere, even outside the repository, and leaving it out would
        # lock without it.
        if mode == "120000":
            raise RelockError(f"{path} is a symbolic link")
        if mode in ("100644", "100755"):
            found[path] = oid
    return found


def content(revision: str, env: dict[str, str] | None = None) -> bytes:
    return git(".", "cat-file", "blob", revision, env=env).encode(errors="surrogateescape")


def merge_file(path: str, sides: list[str | None], objects: Path) -> bytes | None:
    """git merge's own result for two changed versions of a file, or None if they conflict.
    `sides` are the base, ours and theirs. git merge-tree merges throwaway commits that hold
    only this file, kept in the object folder `objects` so the repository gains no objects."""
    real = os.path.abspath(git(".", "rev-parse", "--git-path", "objects").strip())
    env = {
        **os.environ,
        "GIT_OBJECT_DIRECTORY": str(objects),
        "GIT_ALTERNATE_OBJECT_DIRECTORIES": real,
        "GIT_AUTHOR_NAME": "relock",
        "GIT_AUTHOR_EMAIL": "relock@localhost",
        "GIT_COMMITTER_NAME": "relock",
        "GIT_COMMITTER_EMAIL": "relock@localhost",
    }
    commits: list[str] = []
    for oid in sides:
        # Nested trees, so that .gitattributes patterns match the same path as in the repository.
        tree = git(".", "mktree", "-z", env=env, input=b"").strip()
        if oid:
            entry = f"100644 blob {oid}"
            for name in reversed(path.split("/")):
                listing = f"{entry}\t{name}\0".encode(errors="surrogateescape")
                tree = git(".", "mktree", "-z", env=env, input=listing).strip()
                entry = f"040000 tree {tree}"
        parents = ["-p", commits[0]] if commits else []
        commits.append(
            git(
                ".", "commit-tree", "--no-gpg-sign", "-m", "relock", *parents, tree, env=env
            ).strip()
        )
    result = git_process(".", "merge-tree", "--write-tree", commits[1], commits[2], env=env)
    if result.returncode == 1:
        return None
    if result.returncode != 0:
        message = result.stderr.decode(errors="replace").strip()
        raise RelockError(f"git merge-tree failed (git 2.38 or later is needed): {message}")
    return content(f"{result.stdout.split()[0].decode()}:{path}", env)


def merge_manifests(
    commits: tuple[str | None, str, str], folder: str, names: tuple[str, ...], objects: Path
) -> dict[str, bytes]:
    """The merged content of every manifest, as git merges it, or an error that names the ones
    with conflicting changes."""
    trees = [manifests(commit, folder, names) for commit in commits]
    merged, conflicts = {}, []
    for path in sorted(set().union(*trees)):
        base, ours, theirs = (tree.get(path) for tree in trees)
        if ours == theirs or base == theirs:
            if ours:
                merged[path] = content(ours)
        elif base == ours:
            if theirs:
                merged[path] = content(theirs)
        elif (
            ours
            and theirs
            and (data := merge_file(path, [base, ours, theirs], objects)) is not None
        ):
            merged[path] = data
        else:  # conflicting changes, or changed on one side and deleted on the other
            conflicts.append(path)
    if conflicts:
        listed = ", ".join(conflicts)
        verb = "has" if len(conflicts) == 1 else "have"
        raise RelockError(f"{listed} {verb} conflicting changes")
    return merged


def lock(tool: Tool, folder: Path) -> None:
    """Run the tool's lock command in `folder`, which already holds the lockfile to start from."""
    executable = find(tool.program)
    if not executable:
        raise RelockError(f"{tool.program} was not found on PATH")
    env = {k: v for k, v in os.environ.items() if k not in REPOSITORY_VARIABLES}
    command = lock_command(tool.program, executable, folder)
    result = run(command, cwd=folder, env=env, timeout=LOCK_TIMEOUT)
    if result.returncode != 0:
        output = (result.stderr or result.stdout).decode(errors="replace").strip()
        tail = "\n".join(output.splitlines()[-20:])
        raise RelockError(f"`{tool.program} lock` failed:\n{tail}")


def relock(path: str, base_file: str, ours_file: str, theirs_file: str, tool: Tool) -> None:
    commits = merged_commits(path, base_file, ours_file, theirs_file)
    folder = posixpath.dirname(path)
    # In the system's temporary folder, not inside the repository: lock tools look for settings
    # in parent folders, and above a folder in the repository they would find the working tree,
    # which still holds this branch's unmerged files.
    with tempfile.TemporaryDirectory(prefix="relock-") as scratch:
        objects, tree = Path(scratch, "objects"), Path(scratch, "tree")
        objects.mkdir()
        merged = merge_manifests(commits, folder, tool.manifests, objects)
        projects = [name for name in tool.manifests if name in ("pyproject.toml", "pixi.toml")]
        if not any(posixpath.join(folder, name) in merged for name in projects):
            raise RelockError(f"there is no {' or '.join(projects)} next to it")
        for name, data in merged.items():
            Path(tree, name).parent.mkdir(parents=True, exist_ok=True)
            Path(tree, name).write_bytes(data)
        lockfile = Path(tree, path)
        lockfile.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(theirs_file, lockfile)
        lock(tool, lockfile.parent)
        sides = [Path(file).read_bytes() for file in (base_file, ours_file, theirs_file)]
        keep_changes(tool, *sides, lockfile.read_bytes())
        shutil.copyfile(lockfile, ours_file)


def leave_conflict(base_file: str, ours_file: str, theirs_file: str) -> None:
    """Write the usual conflict markers into `ours_file`, as git's own merge would."""
    labels = ["-L", "ours", "-L", "base", "-L", "theirs"]
    args = ["merge-file", *labels, "--", ours_file, base_file, theirs_file]
    git(".", *args, ok=tuple(range(128)))


def merge_driver(base_file: str, ours_file: str, theirs_file: str, path: str) -> int:
    """Run by git as `relock merge-driver %O %A %B %P`, in the top folder of the working tree.
    Leaves the result in `ours_file` and returns 0, or leaves conflict markers and returns 1."""
    name = PurePosixPath(path).name
    tool = TOOLS.get(name)
    try:
        if tool is None:
            raise RelockError(f"relock cannot lock {name}; it handles {', '.join(TOOLS)}")
        if PurePosixPath(path).is_absolute() or ".." in PurePosixPath(path).parts:
            raise RelockError("the path must be relative to the top of the repository")
        relock(path, base_file, ours_file, theirs_file, tool)
    except RelockError as exc:
        print(printable(f"relock: {path}: {exc}"), file=sys.stderr)
        hint = "Resolve the manifests and `git add` them, then run `relock resolve`."
        print(f"relock: {hint if tool else 'Resolve the conflict by hand.'}", file=sys.stderr)
        try:
            leave_conflict(base_file, ours_file, theirs_file)
        except RelockError as error:
            print(printable(f"relock: could not write conflict markers: {error}"), file=sys.stderr)
        return 1
    print(printable(f"relock: {path}: locked again with `{tool.program} lock`"), file=sys.stderr)
    return 0


def resolve() -> int:
    """Lock again every conflicted lockfile whose manifests are resolved, in the working tree and
    starting from the other side's version, and stage it. Returns 1 if any is left."""
    root = Path(git(".", "rev-parse", "--show-toplevel").strip())
    unmerged: dict[str, dict[str, str]] = {}  # path: {stage: mode}
    for entry in git(root, "ls-files", "--unmerged", "-z").split("\0"):
        if entry:
            info, path = entry.split("\t", 1)
            mode, _, stage = info.split()
            unmerged.setdefault(path, {})[stage] = mode
    lockfiles = sorted(path for path in unmerged if posixpath.basename(path) in TOOLS)
    if not lockfiles:
        print("No conflicted lockfiles.")
        return 0
    left = 0
    for path in lockfiles:
        tool = TOOLS[posixpath.basename(path)]
        folder = posixpath.dirname(path)
        prefix = f"{folder}/" if folder else ""
        waiting = [
            name
            for name in sorted(unmerged)
            if name.startswith(prefix) and posixpath.basename(name) in tool.manifests
        ]
        file = root / path
        try:
            if waiting:
                raise RelockError(f"first resolve and `git add` {', '.join(waiting)}")
            if "120000" in unmerged[path].values() or file.is_symlink():
                raise RelockError("it is a symbolic link")
            if not {"2", "3"} <= unmerged[path].keys():
                raise RelockError("one side deleted it")
            original = file.read_bytes()
            git(root, "checkout", "--theirs", "--", path)
            try:
                lock(tool, file.parent)
                stages = [content(f":{n}:{path}") if n in unmerged[path] else b"" for n in "123"]
                keep_changes(tool, *stages, file.read_bytes())
            except RelockError:
                file.write_bytes(original)
                raise
            git(root, "add", "--", path)
        except (RelockError, OSError) as exc:
            print(printable(f"relock: {path}: {exc}"), file=sys.stderr)
            left += 1
            continue
        print(printable(f"{path}: locked again with `{tool.program} lock` and staged"))
    return 1 if left else 0
