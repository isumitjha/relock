# Changelog

Notable changes to this project. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and versions follow [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.2.0]

### Added

- Lockfile conflicts in `git rebase`, including `git pull --rebase`, are locked again too: for each replayed commit, starting from that commit's lockfile.
- `relock resolve` finishes the lockfile conflicts the driver leaves: once the manifests are resolved and staged, it takes the other side's lockfile, locks again in the working tree and stages the result. The driver's message points to it.
- `relock status` shows where the driver is set up and, for each tracked lockfile, whether git hands it to relock and its tool is on `PATH`. It exits 1 when something is missing, as in a clone where nobody ran `relock install`.

## [0.1.0]

### Added

- `relock install` adds `uv.lock`, `poetry.lock` and `pixi.lock`, for each tool on `PATH`, to `.gitattributes` and sets up the merge driver in the repository's git config, or the global one with `--global`. `relock uninstall` removes exactly that.
- During `git merge` and `git pull`, the driver merges the manifests itself, exactly as `git merge` does, starts from the other branch's lockfile and runs `uv lock`, `poetry lock` or `pixi lock` in a scratch folder outside the repository, so the result matches the merged manifests without upgrading anything.
- It leaves the lockfile conflicted and says why when a manifest conflicts or is a symbolic link, locking again would undo a version change either side made (checked for `uv.lock` and `poetry.lock`), the lock command fails or times out, the tool is missing, the branches have several merge bases, or the conflict does not come from a merge.
- Runs only programs found in absolute `PATH` entries, without a shell and with timeouts, and keeps `GIT_DIR` and similar variables away from the lock tool.
