# autoFnProjectBuilder

Automated build & publish pipeline for 8-bit FujiNet retro-computer projects.

Once a day it checks a list of GitHub repos for new commits on their tracked
branch. When a repo has changed, it pulls the latest code, builds the disk
images / executables for each configured platform using
[defoogi](https://github.com/FozzTexx/defoogi) (a Docker container bundling all
the cross-compilers — cc65/6502, mads/Mad-Pascal, CMOC/6809, Watcom/x86, …),
and SCPs the artifacts to a server.

## Requirements

- macOS with [Homebrew](https://brew.sh)
- `git`, `gh` (GitHub CLI)
- Docker engine via **Colima** (no Docker Desktop needed)
- SSH access (key/agent) to the SCP target host

## Setup

```bash
./setup.sh
```

This installs Colima + the Docker CLI if missing, starts the Docker daemon,
installs `defoogi`, pulls the build image, and creates the runtime dirs.
To keep the engine running across reboots:

```bash
brew services start colima
```

Then edit `config.json` — set the `scp` destination and review the `repos`.

## Usage

```bash
./monitor.py                 # normal run: check commits -> build changed -> upload -> record SHA
./monitor.py --test          # force a build, stream output live, skip upload (no SHA advance)
./monitor.py --repo NAME     # only this repo (repeatable)
./monitor.py --force --live  # real build + upload, watched live, but don't advance SHA
./monitor.py --no-scp        # build but don't upload (dry run)
./monitor.py --update-image  # only check/pull a newer defoogi image, then exit
./monitor.py --no-image-update  # skip the defoogi image check this run
./monitor.py --help
```

A scheduled daily run is installed with `./install-schedule.sh`.

## How it works

- **State** is tracked per repo in `state/<name>.sha` (last built commit).
- **Repos** are cloned/updated under `repos/` and built with defoogi, which
  mounts the repo root at `/workspace`.
- **Outputs** are discovered per platform via glob and uploaded to the shared
  SCP path (optionally under a per-repo `scp_subdir`).
- The monitor **self-heals** Docker by running `colima start` if the daemon is
  down, so the daily job survives reboots.
- Each run **checks for a newer defoogi image** (`docker pull`) and logs whether
  it updated, so new compiler/toolchain versions are picked up automatically.
  Override the image name with `defoogi_image` in `config.json`.

## Configuration (`config.json`)

- `scp` — upload destination (`user`, `host`, `path`, `port`, `ssh_key`).
- `defoogi_path` — path to the installed `defoogi` script.
- `defoogi_image` — Docker image to pull/run (default `fozztexx/defoogi:latest`).
- `build_notes` — informational record of hard-won per-repo build quirks
  (ignored by the code; read it before touching a repo's build).
- `repos[]` — each repo has `url`, `name`, `branch`, optional `scp_subdir`,
  and a `platforms[]` list. Each platform has:
  - `name` — platform label (also used to disambiguate colliding filenames).
  - `script` — shell run inside defoogi (`/workspace` = repo root). Reference
    paths explicitly (e.g. `make -C /workspace/<subdir> <target>`).
  - `out_subdir` — where built artifacts land, relative to the repo root.
  - `output_glob` — glob(s) selecting the files to upload.
  - `enabled` — set `false` to skip (broken upstream / missing tools).

To add a repo, copy an existing entry and adjust. Build systems differ wildly
between platforms — check each Makefile and see `build_notes` for the gotchas
(Colima home-dir mounts, defoogi's `cd` bug, per-platform targets, macOS
case-collisions, two-stage Atari Pascal builds, missing `nasm`, etc.).

## Currently tracked

| Repo | Platforms | Upload dir |
|------|-----------|-----------|
| fujinet-iss-tracker | atari, apple2, coco | `AUTOBUILD/` |
| fujinet-news | adam, apple2, c16, c64, vic20, atari-pas | `AUTOBUILD/` |
| fujinet-msdos | msdos (11 files), iss | `AUTOBUILD/MSDOS/` |
| fujinet-weather | adam, apple2, atari-pas, c64, coco | `AUTOBUILD/` |
