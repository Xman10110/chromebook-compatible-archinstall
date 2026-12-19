#!/usr/bin/python
"""Boot image maintenance. Keep a verified on-disk copy across interrupted writes."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

from diagnostics import diagnose
from common import boot_target, device_id, exclusive, inventory, require, run

STATE = Path("/var/lib/chromebook-boot")
CONFIG = Path("/etc/chromebook-boot.json")
KEYS = Path("/usr/share/vboot/devkeys")
IMAGE = Path("/boot/initramfs-linux.img")
KERNEL = Path("/boot/vmlinuz-linux")


def validate(image, limit):
    require(0 < image.stat().st_size <= limit, f"Empty or oversized image (limit {limit} bytes)")
    run("futility", "vbutil_kernel", "--verify", image, "--signpubkey",
        KEYS / "kernel_subkey.vbpubk")


def pack(image, cfg):
    require(IMAGE.stat().st_size and KERNEL.stat().st_size, "Missing kernel or initramfs")
    run("mkdepthcharge", "-o", image, "--format", "zimage",
        "--kernel-start", hex(cfg["start"]), "--set-init-size", "--keydir", KEYS,
        "--vmlinuz", KERNEL, "--initramfs", IMAGE,
        "--cmdline", f"root=PARTUUID={cfg['root']} rw rootwait")
    validate(image, cfg["limit"])


def compare(device, image):
    device.seek(0)
    with image.open("rb") as source:
        while chunk := source.read(4 << 20):
            if device.read(len(chunk)) != chunk:
                return False
    return True


def write_image(device, image):
    device.seek(0)
    with image.open("rb") as source:
        shutil.copyfileobj(source, device, 4 << 20)
    device.flush()
    os.fsync(device.fileno())
    require(compare(device, image), "Readback failed. Use recovery before rebooting.")


def sync_state():
    fd = os.open(STATE, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def update(device, cfg, action):
    current, previous = STATE / "current.vboot", STATE / "previous.vboot"
    if action == "verify":
        validate(current, cfg["limit"])
        require(compare(device, current), "Kernel differs from last verified image")
        print("Kernel signature and partition contents verified.")
        return
    with TemporaryDirectory(dir=STATE) as work:
        new = Path(work) / "new.vboot"
        if action == "restore":
            # If the last write failed, current is still the last good image.
            source = current if current.exists() and not compare(device, current) else previous
            validate(source, cfg["limit"])
            shutil.copyfile(source, new)
        else:
            pack(new, cfg)
        with new.open("rb") as stream:
            os.fsync(stream.fileno())
        if current.exists():
            validate(current, cfg["limit"])
            if action != "restore" and compare(device, current):
                if compare(device, new):
                    print("Kernel already up to date.")
                    return
                backup = Path(work) / "backup"
                os.link(current, backup)
                backup.replace(previous)
                sync_state()
        write_image(device, new)
        new.replace(current)
        sync_state()
    print("Depthcharge image written and verified.")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("status", "verify", "rebuild", "restore", "diagnose"))
    parser.add_argument("--report", type=Path, help="Save sanitized diagnostic JSON to a new file")
    args = parser.parse_args()
    action = args.action
    require(not args.report or action == "diagnose", "--report requires diagnose")
    require(os.geteuid() == 0, "Run as root")
    os.umask(0o077)
    STATE.mkdir(exist_ok=True, mode=0o700)
    with (STATE / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        cfg = json.loads(CONFIG.read_text())
        if action == "diagnose":
            report = diagnose(cfg, STATE, validate, compare)
            print(json.dumps(report, indent=2))
            if args.report:
                with args.report.open("x") as dest:
                    json.dump(report, dest, indent=2)
            require(all(report["checks"].values()), "Check failed. Use offline boot repair")
            return
        disk, kernel = boot_target(inventory(), cfg, device_id(os.stat("/").st_dev))
        require(0 < cfg["limit"] <= kernel["size"], "Invalid firmware size limit")
        if action == "status":
            print(json.dumps(cfg, indent=2))
            print("Kernel partition", kernel["path"])
            run("cgpt", "show", disk["path"])
            for file in STATE.glob("*.vboot"):
                print(file, file.stat().st_size, "bytes")
            return
        with os.fdopen(exclusive(kernel["path"], action != "verify"), "rb" if action == "verify" else "r+b") as device:
            require(device_id(os.fstat(device.fileno()).st_rdev) == kernel["maj:min"],
                    "Unexpected partition device")
            update(device, cfg, action)


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, subprocess.CalledProcessError, ValueError, KeyError) as err:
        sys.exit(f"chromebook-boot failed: {err}. Verify or recover before rebooting.")
