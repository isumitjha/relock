"""Running git and the lock tools: absolute PATH entries only, no shell, always a timeout."""

import contextlib
import os
import shutil
import signal
import subprocess
from pathlib import Path

GIT_TIMEOUT = 30  # seconds


class RelockError(Exception):
    pass


def printable(text: str) -> str:
    """Drop non-printable characters except newlines, so output from git or a lock tool cannot
    send escape sequences to the terminal."""
    return "".join(char for char in text if char.isprintable() or char == "\n")


def find(program: str) -> str | None:
    # Only absolute PATH entries: a relative one such as "." would run a program planted in the
    # repository being merged.
    entries = os.environ.get("PATH", os.defpath).split(os.pathsep)
    return shutil.which(program, path=os.pathsep.join(filter(os.path.isabs, entries)))


def run(
    args: list[str],
    *,
    timeout: float,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    input: bytes | None = None,
) -> subprocess.CompletedProcess[bytes]:
    name = Path(args[0]).name
    try:
        # A session of its own, so a timeout also stops whatever the tool started, such as a
        # build backend that would otherwise keep the output pipes open.
        process = subprocess.Popen(
            args,
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL if input is None else subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
    except OSError as exc:
        raise RelockError(f"could not run {name}: {exc}") from exc
    with process:
        try:
            stdout, stderr = process.communicate(input, timeout=timeout)
        except BaseException as exc:
            # Also on Ctrl-C, which the terminal does not send to another session.
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            process.communicate()
            if isinstance(exc, subprocess.TimeoutExpired):
                message = f"{name} {args[1]} did not finish within {timeout} seconds"
                raise RelockError(message) from exc
            raise
    return subprocess.CompletedProcess(args, process.returncode, stdout, stderr)


def git_process(
    repo: str | Path, *args: str, env: dict[str, str] | None = None, input: bytes | None = None
) -> subprocess.CompletedProcess[bytes]:
    executable = find("git")
    if not executable:
        raise RelockError("git was not found on PATH")
    return run([executable, *args], cwd=Path(repo), env=env, input=input, timeout=GIT_TIMEOUT)


def git(
    repo: str | Path,
    *args: str,
    ok: tuple[int, ...] = (0,),
    env: dict[str, str] | None = None,
    input: bytes | None = None,
) -> str:
    result = git_process(repo, *args, env=env, input=input)
    if result.returncode not in ok:
        message = result.stderr.decode(errors="replace").strip()
        raise RelockError(message or f"git {args[0]} exited with {result.returncode}")
    return result.stdout.decode(errors="surrogateescape")
