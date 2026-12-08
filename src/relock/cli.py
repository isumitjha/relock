"""Set up relock as git's merge driver for Python lockfiles, and run it."""

import argparse
import shlex
from importlib.metadata import version
from pathlib import Path

from relock.driver import TOOLS, merge_driver, resolve
from relock.process import RelockError, find, git, printable

KEYS = ("merge.relock.name", "merge.relock.driver")


def attribute(lockfile: str) -> str:
    return f"{lockfile} merge=relock"


def attributes_file() -> Path:
    path = Path(git(".", "rev-parse", "--show-toplevel").strip(), ".gitattributes")
    # git does not read a .gitattributes that is a symbolic link, and it could point anywhere.
    if path.is_symlink():
        raise RelockError(".gitattributes is a symbolic link; not changing it")
    return path


def config_name(scope: str) -> str:
    return "your global git config" if scope == "--global" else "this repository's git config"


def status() -> int:
    """Report whether git hands each tracked lockfile to relock in this clone; 1 if not."""
    root = git(".", "rev-parse", "--show-toplevel").strip()
    found = git(root, "config", "--show-scope", "--get", KEYS[1], ok=(0, 1)).rstrip("\n")
    scope, _, command = found.partition("\t")
    try:
        driver = find(shlex.split(command)[0]) if command else None
    except (ValueError, IndexError):  # unbalanced quotes, or only spaces
        driver = None
    if driver:
        print(printable(f"Driver: {driver} ({scope} git config)"))
    elif command:
        print(
            printable(f"Driver: `{command}` ({scope} git config) cannot run; run `relock install`")
        )
    else:
        print(
            "Driver: not set up in this clone, so git merges lockfiles as text; run `relock install`"
        )
    ready = driver is not None
    lockfiles = [
        path for path in git(root, "ls-files", "-z").split("\0") if Path(path).name in TOOLS
    ]
    values = (
        git(root, "check-attr", "-z", "merge", "--", *lockfiles).split("\0") if lockfiles else []
    )
    for path, value in zip(values[0::3], values[2::3], strict=False):
        tool = TOOLS[Path(path).name]
        executable = find(tool.program)
        if value != "relock":
            print(printable(f"{path}: its merge attribute is {value}, not relock"))
        elif not executable:
            print(printable(f"{path}: {tool.program} is not on PATH"))
        else:
            print(printable(f"{path}: merge=relock, {tool.program} at {executable}"))
        ready = ready and value == "relock" and executable is not None
    if not lockfiles:
        print("No uv.lock, poetry.lock or pixi.lock is tracked here.")
    return 0 if ready else 1


def install(scope: str) -> None:
    executable = find("relock")
    if not executable:
        raise RelockError("relock is not on PATH; install it with `uv tool install` first")
    found = [lockfile for lockfile, tool in TOOLS.items() if find(tool.program)]
    if not found:
        programs = ", ".join(tool.program for tool in TOOLS.values())
        raise RelockError(f"none of {programs} is on PATH")
    path = attributes_file()
    text = (
        path.read_text(encoding="utf-8", errors="surrogateescape", newline="")
        if path.exists()
        else ""
    )
    added = [lockfile for lockfile in found if attribute(lockfile) not in text.splitlines()]
    if added:
        lines = [attribute(lockfile) for lockfile in added]
        # A file whose last line has no newline keeps it that way, so uninstall can restore it.
        if text and not text.endswith("\n"):
            text += "".join(f"\n{line}" for line in lines)
        else:
            text += "".join(f"{line}\n" for line in lines)
        path.write_text(text, encoding="utf-8", errors="surrogateescape", newline="")
        print(f".gitattributes: added {', '.join(added)}")
    else:
        print(f".gitattributes: already has {', '.join(found)}")
    for lockfile, tool in TOOLS.items():
        if lockfile not in found:
            print(f"Skipped {lockfile}: {tool.program} is not on PATH.")
    command = f"{shlex.quote(executable)} merge-driver -- %O %A %B %P"
    for key, value in zip(KEYS, ("relock: lock Python lockfiles again", command), strict=True):
        git(".", "config", scope, key, value)
    print(f"Set merge.relock in {config_name(scope)}.")
    if added:
        print("Commit .gitattributes; everyone else runs `relock install` once in their clone.")


def uninstall(scope: str) -> None:
    path = attributes_file()
    removed = []
    if path.exists():
        text = path.read_text(encoding="utf-8", errors="surrogateescape", newline="")
        ours = {attribute(lockfile) for lockfile in TOOLS}
        kept = []
        lines = text.splitlines(keepends=True)
        for line in lines:
            (removed if line.rstrip("\r\n") in ours else kept).append(line)
        if kept and not text.endswith("\n") and lines[-1] in removed:
            kept[-1] = kept[-1].rstrip("\r\n")  # the newline install put before its lines
        if removed and not kept:
            path.unlink()
        elif removed:
            path.write_text("".join(kept), encoding="utf-8", errors="surrogateescape", newline="")
    if removed:
        print(f".gitattributes: removed {', '.join(line.split()[0] for line in removed)}")
    unset = [key for key in KEYS if git(".", "config", scope, "--get-all", key, ok=(0, 1))]
    for key in unset:
        git(".", "config", scope, "--unset-all", key)
    if unset:
        print(f"Removed merge.relock from {config_name(scope)}.")
    if not removed and not unset:
        print("Nothing to remove.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="relock",
        description="A git merge driver for uv.lock, poetry.lock and pixi.lock: instead of "
        "merging the text, it locks again from the other branch's lockfile, without upgrades.",
    )
    parser.add_argument("--version", action="version", version=version("isumitjha-relock"))
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")
    for name, summary in (
        ("install", "add the lockfiles to .gitattributes and set up the driver in git config"),
        ("uninstall", "remove exactly what install added"),
    ):
        command = commands.add_parser(name, help=summary, description=summary)
        command.add_argument(
            "--global",
            dest="scope",
            action="store_const",
            const="--global",
            default="--local",
            help="use your global git config instead of this repository's",
        )
    commands.add_parser(
        "status",
        help="show whether git uses relock for each lockfile in this clone",
        description="Show where the driver is set up and, for each tracked lockfile, whether git "
        "hands it to relock. Changes nothing. Exit status: 0 when every lockfile is ready, 1 "
        "otherwise.",
    )
    commands.add_parser(
        "resolve",
        help="lock again the conflicted lockfiles whose manifests you have resolved",
        description="Lock again every conflicted lockfile whose manifests are resolved and "
        "staged, starting from the other side's version, and stage it. Exit status: 0 when no "
        "conflicted lockfile is left, 1 otherwise.",
    )
    driver = commands.add_parser(
        "merge-driver",
        help="run by git during a merge",
        description="Run by git as `merge-driver -- %%O %%A %%B %%P`. Exit status: 0 when the "
        "lockfile was locked again, 1 when it was left with conflict markers.",
    )
    for name in ("base", "current", "other", "path"):
        driver.add_argument(name)
    args = parser.parse_args(argv)
    if args.command == "merge-driver":
        return merge_driver(args.base, args.current, args.other, args.path)
    try:
        if args.command == "resolve":
            return resolve()
        if args.command == "status":
            return status()
        (install if args.command == "install" else uninstall)(args.scope)
    except (RelockError, OSError) as exc:
        parser.exit(2, printable(f"relock: {exc}\n"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
