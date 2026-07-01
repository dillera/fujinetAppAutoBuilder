#!/usr/bin/env python3
"""
autoFnProjectBuilder monitor
Checks GitHub repos for new commits, builds with defoogi, SCPs output to server.
"""

import json
import os
import sys
import argparse
import subprocess
import glob
import logging
import shutil
from datetime import datetime
from pathlib import Path

SCRIPT_DIR = Path(__file__).parent.resolve()
STATE_DIR = SCRIPT_DIR / "state"
REPOS_DIR = SCRIPT_DIR / "repos"
LOGS_DIR = SCRIPT_DIR / "logs"

# Runtime options, populated from CLI args in main().
OPTS = {
    "force": False,   # build even when there is no new commit
    "no_scp": False,  # skip uploading build output
    "live": False,    # stream build output to the console in real time
}


def setup_logging(verbose=False):
    log_file = LOGS_DIR / f"monitor-{datetime.now().strftime('%Y-%m-%d')}.log"
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[
            logging.FileHandler(log_file),
            logging.StreamHandler(sys.stdout),
        ],
    )


def load_config():
    config_path = SCRIPT_DIR / "config.json"
    with open(config_path) as f:
        return json.load(f)


def get_latest_commit(repo_url, branch):
    """Use gh CLI to get the latest commit SHA on a branch."""
    # Extract owner/repo from URL
    parts = repo_url.rstrip("/").split("/")
    owner_repo = f"{parts[-2]}/{parts[-1]}"
    result = subprocess.run(
        ["gh", "api", f"repos/{owner_repo}/commits/{branch}", "--jq", ".sha"],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(f"gh api failed for {owner_repo}: {result.stderr.strip()}")
    return result.stdout.strip()


def read_stored_sha(name):
    sha_file = STATE_DIR / f"{name}.sha"
    if sha_file.exists():
        return sha_file.read_text().strip()
    return None


def write_stored_sha(name, sha):
    STATE_DIR.mkdir(exist_ok=True)
    (STATE_DIR / f"{name}.sha").write_text(sha)


def clone_or_pull(repo_url, name, branch, repo_dir):
    # git can exit non-zero when a path fails to check out on a
    # case-insensitive filesystem (e.g. two files differing only in case).
    # That's tolerable: the rest of the tree is still usable, so we warn
    # rather than abort, then verify the checkout actually landed.
    def git(args, must_succeed=False):
        rc = subprocess.run(["git"] + args).returncode
        if rc != 0:
            msg = f"[{name}] git {' '.join(args[:2])} exited {rc}"
            if must_succeed:
                raise RuntimeError(msg)
            logging.warning(f"{msg} (continuing; likely a case-collision checkout)")

    if repo_dir.exists():
        logging.info(f"[{name}] Pulling latest changes")
        git(["-C", str(repo_dir), "fetch", "origin"], must_succeed=True)
        git(["-C", str(repo_dir), "reset", "--hard", f"origin/{branch}"])
    else:
        logging.info(f"[{name}] Cloning {repo_url}")
        git(["clone", "--branch", branch, repo_url, str(repo_dir)])

    if not (repo_dir / ".git").exists():
        raise RuntimeError(f"[{name}] Clone failed — {repo_dir}/.git missing")


def build_platform(repo, repo_dir, platform_cfg, config):
    """Build a single platform. Returns (build_dir, outputs) on success.

    The repo root is mounted at /workspace, so platform scripts reference
    paths like /workspace/<platform>. Success is judged by exit code OR by
    the presence of expected output files (output-exists wins) — several
    upstream Makefiles exit non-zero on hardcoded deploy steps after the
    disk image is already built.
    """
    name = repo["name"]
    platform = platform_cfg["name"]
    script = platform_cfg["script"]
    defoogi = config.get("defoogi_path", "defoogi")
    output_globs = platform_cfg.get("output_glob") or repo.get(
        "output_glob", ["*.atr", "*.dsk", "*.po", "*.img"]
    )

    # Outputs are scanned under out_subdir (relative to the repo root, which is
    # mounted at /workspace). Defaults to the platform name; repos with a
    # different layout (e.g. clients/r2r/<platform>) set it explicitly.
    out_dir = repo_dir / platform_cfg.get("out_subdir", platform)

    # Run the platform script inside defoogi via bash -c. defoogi mounts the
    # current dir (repo root) at /workspace.
    cmd_parts = [defoogi, "bash", "-c", script]

    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    log_path = LOGS_DIR / f"{name}-{platform}-build-{ts}.log"
    logging.info(f"[{name}/{platform}] Building (mount {repo_dir} -> /workspace): {script}")

    with open(log_path, "w") as log_f:
        if OPTS["live"]:
            # Stream build output line-by-line to console and the log file.
            proc = subprocess.Popen(
                cmd_parts,
                cwd=str(repo_dir),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
            )
            prefix = f"[{name}/{platform}] "
            for line in proc.stdout:
                sys.stdout.write(prefix + line)
                sys.stdout.flush()
                log_f.write(line)
            returncode = proc.wait()
        else:
            returncode = subprocess.run(
                cmd_parts,
                cwd=str(repo_dir),
                stdout=log_f,
                stderr=subprocess.STDOUT,
            ).returncode

    outputs = find_outputs(out_dir, output_globs)

    if returncode != 0 and not outputs:
        raise RuntimeError(f"Build failed for {platform} (exit {returncode}); see {log_path}")
    if returncode != 0:
        logging.warning(
            f"[{name}/{platform}] make exited {returncode} but {len(outputs)} "
            f"output file(s) were produced — treating as success. See {log_path}"
        )
    else:
        logging.info(f"[{name}/{platform}] Build succeeded; log at {log_path}")

    return out_dir, outputs


def find_outputs(build_dir, output_globs):
    """Find build output files matching any of the given globs."""
    found = []
    for pattern in output_globs:
        # Use the glob pattern as-is (e.g. "*.atr"); rglob walks subdirs like dist/.
        found.extend(Path(build_dir).rglob(pattern))
    # Filter to actual files, deduplicate
    return list({p for p in found if p.is_file()})


def scp_files(tagged_files, scp_cfg, repo_name, subdir=""):
    """Upload (platform, path) pairs to the SCP target.

    All platforms share one remote directory, so when two platforms produce
    the same filename (e.g. c16/c64/vic20 all emit news.prg) the basename is
    disambiguated with the platform name to avoid clobbering on the server.

    A per-repo `subdir` is appended to the base path (e.g. "MSDOS"), and the
    remote directory is created if needed since scp won't create it.
    """
    if not tagged_files:
        logging.warning(f"[{repo_name}] No output files found to SCP")
        return

    user = scp_cfg["user"]
    host = scp_cfg["host"]
    remote_path = scp_cfg["path"].rstrip("/") + "/"
    if subdir:
        remote_path += subdir.strip("/") + "/"
    port = str(scp_cfg.get("port", 22))
    ssh_key = scp_cfg.get("ssh_key", "")

    ssh_base = ["ssh", "-p", port]
    scp_args = ["scp", "-P", port]
    if ssh_key:
        ssh_base += ["-i", ssh_key]
        scp_args += ["-i", ssh_key]

    # Ensure the remote target directory exists.
    mk = subprocess.run(ssh_base + [f"{user}@{host}", "mkdir", "-p", remote_path])
    if mk.returncode != 0:
        raise RuntimeError(f"[{repo_name}] Failed to create remote dir {remote_path}")

    from collections import Counter
    name_counts = Counter(f.name for _, f in tagged_files)

    for platform, f in tagged_files:
        # Disambiguate only when the basename collides within this batch.
        if name_counts[f.name] > 1:
            remote_name = f"{f.stem}-{platform}{f.suffix}"
        else:
            remote_name = f.name
        dest = f"{user}@{host}:{remote_path}{remote_name}"
        logging.info(f"[{repo_name}] SCPing {f.name} -> {dest}")
        result = subprocess.run(scp_args + [str(f), dest])
        if result.returncode != 0:
            raise RuntimeError(f"SCP failed for {f}")
        logging.info(f"[{repo_name}] Uploaded {remote_name}")


def process_repo(repo, config):
    name = repo["name"]
    url = repo["url"]
    branch = repo.get("branch", "main")

    logging.info(f"[{name}] Checking {url} branch={branch}")

    latest_sha = get_latest_commit(url, branch)
    stored_sha = read_stored_sha(name)

    if latest_sha == stored_sha:
        if OPTS["force"]:
            logging.info(f"[{name}] No changes (SHA {latest_sha[:12]}) — forcing build anyway")
        else:
            logging.info(f"[{name}] No changes (SHA {latest_sha[:12]})")
            return False
    else:
        logging.info(f"[{name}] New commit: {latest_sha[:12]} (was {(stored_sha or 'none')[:12]})")

    repo_dir = REPOS_DIR / name
    clone_or_pull(url, name, branch, repo_dir)

    # Build each enabled platform.
    platforms = repo.get("platforms") or []
    all_outputs = []
    platform_errors = []
    built_platforms = []

    for platform_cfg in platforms:
        pname = platform_cfg["name"]
        if not platform_cfg.get("enabled", True):
            logging.info(f"[{name}/{pname}] Skipped (disabled)")
            continue
        try:
            _, outputs = build_platform(repo, repo_dir, platform_cfg, config)
            logging.info(
                f"[{name}/{pname}] Found {len(outputs)} output file(s): "
                f"{[f.name for f in outputs]}"
            )
            all_outputs.extend((pname, f) for f in outputs)
            built_platforms.append(pname)
        except Exception as e:
            logging.error(f"[{name}/{pname}] {e}")
            platform_errors.append(pname)

    # All platforms share a single SCP target path.
    if OPTS["no_scp"]:
        logging.info(
            f"[{name}] --no-scp: skipping upload of {len(all_outputs)} file(s): "
            f"{[f.name for _, f in all_outputs]}"
        )
    else:
        scp_files(all_outputs, config["scp"], name, subdir=repo.get("scp_subdir", ""))

    if platform_errors:
        # Don't store the SHA so we retry next run, but report what did upload.
        raise RuntimeError(
            f"{len(platform_errors)} platform(s) failed: {platform_errors}; "
            f"{len(all_outputs)} file(s) uploaded. SHA not advanced."
        )

    # In test runs we don't advance the stored SHA, so the next real run still builds.
    if OPTS["force"] or OPTS["no_scp"]:
        logging.info(f"[{name}] Test run — not advancing stored SHA")
    else:
        write_stored_sha(name, latest_sha)
    return True


def ensure_docker():
    """Ensure the Docker daemon is reachable, starting Colima if needed.

    Lets the unattended daily run self-heal after a reboot when Colima
    isn't already running (e.g. `brew services` not enabled).
    """
    def docker_up():
        return subprocess.run(
            ["docker", "info"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        ).returncode == 0

    if docker_up():
        return

    if not shutil.which("colima"):
        raise RuntimeError(
            "Docker daemon not reachable and colima not installed. Run ./setup.sh."
        )

    logging.info("Docker daemon not reachable; starting Colima...")
    subprocess.run(["colima", "start"], stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)

    if not docker_up():
        raise RuntimeError(
            "Docker daemon still not reachable after 'colima start'. "
            "Try: colima delete && colima start"
        )
    logging.info("Colima started; Docker daemon is reachable.")


def update_defoogi_image(config):
    """Pull the defoogi Docker image and report whether it was updated.

    Compares the image ID before and after `docker pull` so a daily run picks
    up new compiler/toolchain versions automatically. Non-fatal: a failed pull
    (e.g. offline) logs a warning and falls back to the existing local image.
    """
    image = config.get("defoogi_image", "fozztexx/defoogi:latest")

    def image_id():
        r = subprocess.run(
            ["docker", "image", "inspect", "--format", "{{.Id}}", image],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
        )
        return r.stdout.strip() if r.returncode == 0 else None

    before = image_id()
    logging.info(f"Checking for a newer defoogi image ({image})...")
    pull = subprocess.run(
        ["docker", "pull", image],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
    )
    if pull.returncode != 0:
        last_line = (pull.stdout.strip().splitlines() or [""])[-1]
        if before:
            logging.warning(
                f"docker pull {image} failed; using existing local image. "
                f"({last_line})"
            )
            return
        raise RuntimeError(f"docker pull {image} failed and no local image exists")

    after = image_id()
    if before is None:
        logging.info(f"Pulled defoogi image {image} (was not present locally)")
    elif before != after:
        logging.info(f"Updated defoogi image {image} to a newer version")
    else:
        logging.info("defoogi image is already up to date")


def parse_args():
    p = argparse.ArgumentParser(
        description="Monitor GitHub repos, build with defoogi, SCP output to server."
    )
    p.add_argument(
        "--test", action="store_true",
        help="Test mode: force a build, stream output live, debug logging, and skip "
             "the SCP upload (equivalent to --force --live --no-scp --verbose).",
    )
    p.add_argument("--force", action="store_true",
                   help="Build even when there is no new commit.")
    p.add_argument("--no-scp", action="store_true",
                   help="Build but do not upload output (dry run).")
    p.add_argument("--live", action="store_true",
                   help="Stream build output to the console in real time.")
    p.add_argument("--verbose", "-v", action="store_true",
                   help="Enable debug-level logging.")
    p.add_argument("--repo", metavar="NAME", action="append",
                   help="Only process the named repo (repeatable).")
    p.add_argument("--no-image-update", action="store_true",
                   help="Skip checking/pulling a newer defoogi Docker image.")
    p.add_argument("--update-image", action="store_true",
                   help="Only check/pull a newer defoogi image, then exit.")
    return p.parse_args()


def main():
    args = parse_args()

    OPTS["force"] = args.force or args.test
    OPTS["no_scp"] = args.no_scp or args.test
    OPTS["live"] = args.live or args.test

    for d in (STATE_DIR, REPOS_DIR, LOGS_DIR):
        d.mkdir(exist_ok=True)

    setup_logging(verbose=args.verbose or args.test)
    config = load_config()

    mode = "TEST" if args.test else "monitor"
    logging.info(f"=== autoFnProjectBuilder {mode} run ===")

    try:
        ensure_docker()
    except Exception as e:
        logging.error(f"Docker not available: {e}")
        sys.exit(1)

    if not args.no_image_update:
        try:
            update_defoogi_image(config)
        except Exception as e:
            logging.error(f"defoogi image update failed: {e}")
            sys.exit(1)
    if args.update_image:
        logging.info("=== Done: image update only ===")
        sys.exit(0)

    built = 0
    errors = 0

    for repo in config.get("repos", []):
        if args.repo and repo["name"] not in args.repo:
            continue
        if not repo.get("enabled", True):
            logging.info(f"[{repo['name']}] Skipped (disabled)")
            continue
        try:
            if process_repo(repo, config):
                built += 1
        except Exception as e:
            logging.error(f"[{repo['name']}] ERROR: {e}")
            errors += 1

    logging.info(f"=== Done: {built} built, {errors} errors ===")
    sys.exit(1 if errors else 0)


if __name__ == "__main__":
    main()
