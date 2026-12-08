# relock

[![CI](https://github.com/isumitjha/relock/actions/workflows/ci.yml/badge.svg)](https://github.com/isumitjha/relock/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

When two branches both add a dependency, both change the lockfile, and git merges `uv.lock`, `poetry.lock` or `pixi.lock` line by line like any other text. The result is a conflict in a generated file that nobody should edit by hand, and the fix is always the same: resolve `pyproject.toml`, keep one side's lockfile and lock again. People have asked the tools to make this automatic for years: [poetry#496](https://github.com/python-poetry/poetry/issues/496) has been open since 2018, and so is [uv#5633](https://github.com/astral-sh/uv/issues/5633).

`relock` is a git merge driver that does that step for you. When a merge reaches a lockfile, it takes the other branch's lockfile and runs the tool's own lock command on the merged manifests, without upgrading anything, so the result is the lockfile the merged `pyproject.toml` asks for. When it cannot do that safely, it leaves the lockfile conflicted and tells you why.

## Install

Requires Python 3.13+, git 2.38+, and uv, Poetry or pixi, on macOS or Linux.

```sh
uv tool install git+https://github.com/isumitjha/relock
```

## Usage

Set it up once in each clone:

```console
$ relock install
.gitattributes: added uv.lock
Skipped poetry.lock: poetry is not on PATH.
Skipped pixi.lock: pixi is not on PATH.
Set merge.relock in this repository's git config.
Commit .gitattributes; everyone else runs `relock install` once in their clone.
$ git add .gitattributes && git commit -m "Resolve lockfile conflicts with relock"
```

From then on, `git merge`, `git rebase` and `git pull` lock again whenever both sides changed a lockfile:

```console
$ git merge feature/search
relock: uv.lock: locked again with `uv lock`
Auto-merging pyproject.toml
Auto-merging uv.lock
Merge made by the 'ort' strategy.
 pyproject.toml | 1 +
 uv.lock        | 3 ++-
 2 files changed, 3 insertions(+), 1 deletion(-)
```

If both branches added a dependency on the same line, `pyproject.toml` itself conflicts, and only you can decide what it should say. `relock` then leaves the lockfile conflicted too, until you have fixed the manifest:

```console
$ git merge feature/search
relock: uv.lock: pyproject.toml has conflicting changes
relock: Resolve the manifests and `git add` them, then run `relock resolve`.
Auto-merging pyproject.toml
CONFLICT (content): Merge conflict in pyproject.toml
Auto-merging uv.lock
CONFLICT (content): Merge conflict in uv.lock
Automatic merge failed; fix conflicts and then commit the result.
$ git add pyproject.toml      # once its conflict is fixed
$ relock resolve
uv.lock: locked again with `uv lock` and staged
$ git commit --no-edit
```

`relock install --global` puts the driver in your global git config instead, so it also works in other clones whose `.gitattributes` already lists the lockfiles. That includes every repository you clone later: as soon as its committed `.gitattributes` names relock, each merge, pull or rebase there runs the lock tool on the manifests of the branch you merge in, which can run code and contact hosts that branch chooses (package indexes, find-links, git sources, build backends, Poetry plugins). Prefer `relock install` in each repository you trust. `relock uninstall` (with `--global` for the global config) removes exactly what `install` added.

The driver lives in each clone's git config, and git quietly merges lockfiles as text in a clone where nobody ran `relock install`. `relock status` shows whether git uses `relock` here, changes nothing, and exits 1 if something is missing:

```console
$ relock status
Driver: not set up in this clone, so git merges lockfiles as text; run `relock install`
uv.lock: merge=relock, uv at /home/me/.local/bin/uv
```

| Exit code | Meaning |
| --------- | ------- |
| 0 | `install` or `uninstall` finished; the driver locked the lockfile again; `resolve` left no lockfile conflicted; `status` found everything set up |
| 1 | The driver left the lockfile conflicted (see below), `resolve` could not lock a conflicted lockfile, or `status` found something missing |
| 2 | Invalid options, not inside a git working tree, no lock tool or `relock` on `PATH`, `.gitattributes` could not be changed, or git failed |

## How it works

`relock install` adds a line such as `uv.lock merge=relock` to the `.gitattributes` at the top of the repository for every lockfile whose tool is on `PATH`. Without a slash, the pattern matches lockfiles in any folder. It then sets `merge.relock.driver` in the repository's git config to the absolute path of `relock`, followed by `merge-driver -- %O %A %B %P`.

git runs the driver only when both branches changed the same lockfile. At that moment the working tree still holds your branch's `pyproject.toml`, not the merged one, so `relock` works out the merged manifests itself:

1. It finds the commits being merged. `git merge` names the other branch's commit in a `GITHEAD_<commit>` variable. A rebase replays your commits one at a time onto the new base, so there the other side is the commit being replayed, which git's rebase state names, and the merge base is its parent. A commit only counts if it, the current commit and the merge base hold exactly the three lockfile versions git passed to the driver.
2. It merges the manifests in the lockfile's folder and below, and those directly in each folder above it, where the tools look for settings. The manifests are `pyproject.toml` and `uv.toml` for uv, `pyproject.toml` and `poetry.toml` for Poetry, and `pixi.toml` and `pyproject.toml` for pixi. A file changed on both sides is merged by `git merge-tree`, on throwaway commits that hold only that file and are kept out of the repository, so the result and any conflict are the ones `git merge` itself arrives at. It stops if a manifest has conflicting changes, was changed on one branch and deleted on the other, or is a symbolic link.
3. It writes the merged manifests and the other branch's lockfile into a scratch folder in the system's temporary folder, runs the lock command there, hands the new lockfile to git and deletes the folder. The scratch folder is outside the repository on purpose: the tools also read settings from parent folders, and above a folder inside the repository they would find your branch's unmerged files.

| Lockfile | Lock command |
| -------- | ------------ |
| `uv.lock` | `uv lock` |
| `poetry.lock` | `poetry lock --no-interaction`, with `--no-update` on Poetry 1 |
| `pixi.lock` | `pixi lock` |

None of them upgrades: every version in the other branch's lockfile that the merged manifests still allow stays as it is, and packages that lockfile does not have are resolved fresh. Starting from one side's lockfile can still lose something only the other side's lockfile has, such as a version bump made without touching `pyproject.toml`, or the version your branch locked for a package it added. So for `uv.lock` and `poetry.lock`, relock compares the package versions in the base, both sides and the result, and leaves the conflict, naming the packages, when a version that either side changed (or a package it added or removed) does not come out the same. `pixi.lock` is YAML, which Python's standard library cannot read, so pixi lockfiles get no such check: a change that only your side's `pixi.lock` holds can be lost, and `pixi lock --check` or a look at the diff is the way to catch it.

### When the conflict is left to you

The driver exits 1, git reports the lockfile as conflicted, and the file holds git's text merge of both versions, with conflict markers where they clash. The first line of the message says why:

- a manifest has conflicting changes, was changed on one branch and deleted on the other, or is a symbolic link;
- locking again would undo a version change one side made (`uv.lock` and `poetry.lock`);
- the lockfile's folder has no `pyproject.toml` (or `pixi.toml` for pixi);
- the lock command failed (its last lines are shown) or ran for more than 5 minutes;
- the tool for this lockfile is not on `PATH`;
- the conflict comes from a cherry-pick, `git stash pop` or anything else but `git merge`, `git rebase` and `git pull`;
- the branches have more than one merge base, as after merging each other back and forth;
- the project needs more than its manifests to lock: metadata that is computed at build time, such as a version taken from git tags or a file, or a path dependency outside the lockfile's folder.

Then resolve the manifests, `git add` them and run `relock resolve`. For every conflicted lockfile whose manifests are no longer conflicted, it takes the other side's version (`git checkout --theirs`), runs the lock command in the lockfile's folder of your working tree, where the whole project is available, and stages the result. If locking fails, or would undo a version change one side made, it puts the file back as it was, and the lockfile stays conflicted. This also covers cherry-picks and projects that need more than their manifests to lock.

## Safety

- `install` and `uninstall` change only the `.gitattributes` at the top of the repository and the `merge.relock` keys in the repository's git config, or in your global git config with `--global`. `uninstall` removes exactly the lines and keys that `install` writes, keeps everything else in the file byte for byte, and deletes `.gitattributes` only if nothing else is left in it. A `.gitattributes` that is a symbolic link is left alone.
- The driver writes only the merge result to the file git gives it, and a scratch folder in the system's temporary folder that it deletes afterwards. It adds no objects to the repository, and your working tree does not change while git merges. `resolve` changes only conflicted lockfiles, and never one that is a symbolic link.
- Only programs found in an absolute `PATH` entry are run, never one from a relative entry such as `.`, which would run a file from the repository. They get a fixed argument list (no shell) and a timeout: 30 seconds for git, 5 minutes for the lock command, after which everything it started is stopped. The lock command reads no input.
- The lock command does not inherit variables such as `GIT_DIR` that tie git to this repository, so a git dependency it fetches cannot touch your repository.
- Messages from git and the lock tools are shown without non-printable characters, so they cannot send escape sequences to the terminal.
- Locking does what running the lock command yourself would do: it may download package metadata and, for a package that only publishes a source distribution, build it, which runs that package's build code. A merge can therefore run code that the merged manifests point to, so install `relock` only in repositories whose branches you would lock yourself.

## Development

```sh
uv sync
uv run ruff check . && uv run ruff format --check . && uv run ty check
uv run pytest
```

The tests merge real branches in throwaway repositories, isolated from your git config. A stand-in for uv, Poetry and pixi records how it was called and writes a small lockfile, so they run offline; one more test merges with the real uv when it can lock offline. See [CONTRIBUTING.md](CONTRIBUTING.md) and [CHANGELOG.md](CHANGELOG.md).

## License

[MIT](LICENSE)
