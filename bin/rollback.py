#!/usr/bin/env python3
"""Track an opt-in example installation and restore only its files."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

FSTAB = Path("/etc/fstab")
ROOT = Path("/etc/systemd/system")
RETRY = "sshfs-data-retry.service"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(path):
    require(not path.is_symlink() and path.is_file(), f"Expected regular file: {path}")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def unrelated(data, target):
    return [line for line in data.splitlines()
            if line.strip() and (len(line.split()) < 2 or line.split()[1] != target
                                 or line.lstrip().startswith("#"))]


def plan(target, services, retry):
    require(re.fullmatch(r"/[A-Za-z0-9_./-]+", target)
            and all(part not in ("", ".", "..") for part in target.split("/")[1:]),
            "Use a simple absolute mount path without whitespace")
    require(services and len(set(services)) == len(services) and all(
        re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_@.-]*\.service", u)
                             and u != RETRY for u in services), "Invalid service name")
    unit = subprocess.check_output(
        ["systemd-escape", "-p", "--suffix=mount", target], text=True).strip()
    folder = ROOT / (unit + ".d")
    paths = [folder / "80-network-order.conf"]
    paths += [ROOT / (u + ".d") / "90-sshfs-guard.conf" for u in services]
    if retry:
        paths += [folder / "90-sshfs-retry.conf", ROOT / RETRY]
    return unit, paths


def ctl(*args):
    subprocess.run(["systemctl", *args], check=True)


def run(args):
    state = args.directory
    require(state.is_absolute(), "Use an absolute backup directory")
    manifest = state / "plan.json"
    backup = state / "fstab.before"
    seal = state / "installed.json"
    if args.action == "before":
        require(args.mount and args.services, "Specify mount path and services")
        _, paths = plan(args.mount, args.services, args.retry)
        for path in paths:
            require(not os.path.lexists(path), f"Already exists: {path}")
            require(not path.parent.is_symlink(), f"Symlink directory: {path.parent}")
        original = digest(FSTAB)
        state.mkdir(mode=0o700)
        backup.write_bytes(FSTAB.read_bytes())
        manifest.write_text(json.dumps([args.mount, args.services, args.retry, original]))
        print("Saved baseline in", state)
        return
    require(not args.mount and not args.services and not args.retry,
            "Use only the original backup directory for this action")
    require(not state.is_symlink() and state.stat().st_uid == os.geteuid()
            and state.stat().st_mode & 0o077 == 0, "Unsafe backup directory")
    target, services, retry, original = json.loads(manifest.read_text())
    unit, paths = plan(target, services, retry)
    require(digest(backup) == original, "Backup differs from baseline")
    require(all(not f.parent.is_symlink() for f in paths), "Unexpected symlink")
    hashes = {str(f): digest(f) for f in [FSTAB, *paths]}
    if args.action == "record":
        require(unrelated(backup.read_text(), target) == unrelated(FSTAB.read_text(), target),
                "Unrelated fstab changes. Review manually.")
        entries = [line.split() for line in FSTAB.read_text().splitlines()
                   if line.strip() and not line.lstrip().startswith("#")
                   and line.split()[1:2] == [target]]
        require(len(entries) == 1 and entries[0][2:3] == ["fuse.sshfs"],
                "Expected one fuse.sshfs entry for this mount")
        with seal.open("x") as out:
            json.dump(hashes, out)
        print("Recorded installation. Review the plan before applying rollback.")
        return
    require(hashes == json.loads(seal.read_text()), "Files changed since record. Review manually.")
    print("Stop:", *services, unit)
    print("Remove:", *paths, sep="\n")
    print("Restore:", backup, "->", FSTAB)
    if args.action == "preview":
        return
    require(target == str(Path(target).resolve()) and Path(target).is_dir(),
            "Expected an existing mount path without symlinks")
    mounted = subprocess.run(["mountpoint", "-q", target])
    if mounted.returncode == 0:
        actual = subprocess.check_output(
            ["findmnt", "-rn", "-M", target, "-o", "FSTYPE,SOURCE"], text=True).split()
        expected = subprocess.check_output(
            ["findmnt", "-srn", "--tab-file", FSTAB, "-M", target, "-o", "FSTYPE,SOURCE"],
            text=True).split()
        require(len(actual) == 2 and actual == expected and actual[0] == "fuse.sshfs",
                "Active mount differs from tracked fstab")
    else:
        require(mounted.returncode == 32, "Cannot check mount state")
    if retry:
        ctl("stop", RETRY)
    ctl("stop", *services)
    ctl("stop", unit)
    require(subprocess.run(["mountpoint", "-q", target]).returncode == 32,
            "Expected an existing, unmounted directory")
    if retry:
        ctl("stop", RETRY)
    require(digest(FSTAB) == hashes[str(FSTAB)], "fstab changed during rollback")
    for path in paths:
        require(digest(path) == hashes[str(path)], f"Changed file: {path}")
        path.unlink()
    if original != hashes[str(FSTAB)]:
        with tempfile.TemporaryDirectory(dir=FSTAB.parent) as tmp:
            restored = Path(tmp) / "fstab"
            subprocess.run(["cp", "-a", "--", FSTAB, restored], check=True)
            restored.write_bytes(backup.read_bytes())
            os.replace(restored, FSTAB)
    ctl("daemon-reload")
    print("Restored configuration. Verify storage before starting consumers.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["before", "record", "preview", "apply"])
    parser.add_argument("directory", type=Path)
    parser.add_argument("mount", nargs="?")
    parser.add_argument("services", nargs="*")
    parser.add_argument("--retry", action="store_true")
    try:
        require(os.geteuid() == 0, "Run as root")
        run(parser.parse_args())
    except (ValueError, OSError, subprocess.SubprocessError) as err:
        sys.exit(f"Stopped: {err}")
