"""Stands in for uv, poetry and pixi in the tests: records every call and writes a small,
deterministic lockfile, without the network.

Like the real tools, `lock` works on the nearest folder, from the current one up, that holds
the manifest, and records the nearest uv.toml from there up, where uv finds its settings. It
reads the dependency names from the manifest (pyproject.toml's [project] dependencies, or
pixi.toml's [dependencies]) and keeps the version of every package that the existing lockfile
already has, as the real tools do without an upgrade flag. New packages get FAKE_VERSION
(default 1.0).

FAKE_FAIL      exit 1 with an error message from `lock`
FAKE_HANG      sleep in `lock` for this many seconds, with a child that sleeps as long
FAKE_POETRY    the version `poetry --version` reports (default 2.1.0)
"""

import json
import os
import re
import subprocess
import sys
import time
import tomllib
from pathlib import Path

LOCKFILE = {"uv": "uv.lock", "poetry": "poetry.lock", "pixi": "pixi.lock"}
MANIFEST = {"uv": "pyproject.toml", "poetry": "pyproject.toml", "pixi": "pixi.toml"}


def upward(start: Path, name: str) -> Path | None:
    return next((folder for folder in (start, *start.parents) if (folder / name).is_file()), None)


def render(versions: dict[str, str], tool: str = "uv") -> str:
    """A lockfile with a [[package]] table per package, as in uv.lock and poetry.lock."""
    tables = (
        f'\n[[package]]\nname = "{name}"\nversion = "{versions[name]}"\n'
        for name in sorted(versions)
    )
    return f"# {tool} lockfile\n" + "".join(tables)


def dependencies(tool: str) -> list[str]:
    if tool == "pixi":
        return list(tomllib.loads(Path("pixi.toml").read_text())["dependencies"])
    requirements = tomllib.loads(Path("pyproject.toml").read_text())["project"]["dependencies"]
    return [re.split(r"[^A-Za-z0-9._-]", requirement)[0] for requirement in requirements]


def main() -> None:
    tool, *args = sys.argv[1:]
    project = upward(Path.cwd(), MANIFEST[tool])
    settings = upward(project, "uv.toml") if project else None
    lockfile = Path(project or ".", LOCKFILE[tool])
    start = lockfile.read_text() if lockfile.exists() else None
    files = {
        str(path): path.read_text(errors="replace")
        for path in sorted(Path().rglob("*"))
        if path.is_file() and ".git" not in path.parts
    }
    call = {
        "tool": tool,
        "args": args,
        "cwd": os.getcwd(),
        "project": str(project),
        "settings": (settings / "uv.toml").read_text() if settings else None,
        "settings_folder": str(settings) if settings else None,
        "files": files,
        "lockfile": start,
        "git_env": sorted(name for name in os.environ if name.startswith("GIT_")),
        "stdin_is_devnull": os.path.samestat(os.fstat(0), os.stat(os.devnull)),
    }
    with open(os.environ["RELOCK_TEST_LOG"], "a", encoding="utf-8") as log:
        log.write(json.dumps(call) + "\n")
    if args == ["--version"]:
        print(f"Poetry (version {os.environ.get('FAKE_POETRY', '2.1.0')})")
        return
    if args[0] != "lock":
        sys.exit(f"unexpected call: {tool} {' '.join(args)}")
    if not project:
        sys.exit(f"error: no {MANIFEST[tool]} found")
    os.chdir(project)
    if os.environ.get("FAKE_HANG"):
        # A child that keeps the output pipes open, as a build backend would.
        subprocess.Popen(
            [sys.executable, "-c", f"import time; time.sleep({os.environ['FAKE_HANG']})"]
        )
        time.sleep(float(os.environ["FAKE_HANG"]))
    if os.environ.get("FAKE_FAIL"):
        sys.exit(f"error: \x1b[31mno solution\x1b[0m for {os.environ['FAKE_FAIL']}")
    locked = {
        package["name"]: package["version"]
        for package in tomllib.loads(start or "").get("package", [])
    }
    version = os.environ.get("FAKE_VERSION", "1.0")
    packages = {name: locked.get(name, version) for name in dependencies(tool)}
    lockfile.write_text(render(packages, tool))


if __name__ == "__main__":
    main()
