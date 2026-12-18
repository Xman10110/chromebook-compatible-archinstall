#!/usr/bin/python
"""Run from an Archiso root console. All destructive paths require a typed token."""
import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys

import adapter
import boards
import storage
from common import (DISK, GIB, children, device_id, inventory, layout, read,
                    require, run, unique)

HERE = Path(__file__).resolve().parent
MOUNT = Path("/mnt")


def select(rows):
    disks = [r for r in rows if r["type"] == "disk" and DISK.fullmatch(r["path"])]
    require(disks, "No supported disks detected")
    for i, d in enumerate(disks, 1):
        print(f"[{i}] {d['path']}  {d['size']/GIB:.1f} GiB  {d['tran'] or 'local'}"
              f"  {d['model']!r}  serial {d['serial']!r}")
        for p in children(rows, d):
            print(f"    {p['path']}  {p['size']/GIB:.2f} GiB  {p['fstype'] or '-'}"
                  f"  {p['label']!r}  {p['mountpoints']!r}")
    answer = input("Disk number (Enter to quit) > ").strip()
    if not answer:
        return None
    require(answer.isdecimal() and 1 <= int(answer) <= len(disks), "Invalid selection")
    return disks[int(answer) - 1]


def confirm(action, disk):
    token = f"{action} {disk['path']}"
    print(f"{disk['path']}  {disk['size']/GIB:.1f} GiB  {disk['model']!r}  {disk['serial']!r}")
    return input(f"Type {token} to continue > ") == token


def check_mount():
    require(MOUNT.is_dir() and not MOUNT.is_symlink() and not MOUNT.is_mount()
            and not any(MOUNT.iterdir()), "Need an empty, unmounted /mnt")


@contextmanager
def mounted(disk, root):
    check_mount()
    rows = inventory()
    current = storage.disk_for(rows, disk)
    storage.check_unused(rows, current)
    _, part = layout(rows, current)
    require(part["partuuid"] == root["partuuid"] and part["fstype"] == "ext4",
            "Target root changed or not ext4")
    run("mount", "-t", "ext4", "PARTUUID=" + part["partuuid"], MOUNT)
    try:
        require(device_id(MOUNT.stat().st_dev) == part["maj:min"], "Mounted wrong root")
        yield
    finally:
        os.sync()
        run("umount", "-R", MOUNT)


def chroot(*args):
    run("arch-chroot", MOUNT, *args)


def packages():
    files = []
    for name in ("chromebook-vboot-utils", "chromebook-depthcharge-tools"):
        pkg = unique(list(HERE.glob(name + "-*.pkg.tar.zst")), f"Missing or duplicate {name} package")
        require(read("pacman", "-Qp", pkg).split()[0] == name, f"Invalid package {pkg}")
        files.append(pkg)
    return files


def deploy(cfg, files):
    cache = MOUNT / "var/cache/chromebook-boot"
    cache.mkdir(parents=True, exist_ok=True)
    for pkg in files:
        shutil.copyfile(pkg, cache / pkg.name)
    chroot("pacman", "-U", "--needed", "--noconfirm",
           *[f"/var/cache/chromebook-boot/{p.name}" for p in files])
    for source, destination, mode in (
        ("common.py", "usr/local/lib/chromebook-boot/common.py", 0o644),
        ("boot.py", "usr/local/lib/chromebook-boot/boot.py", 0o755),
        ("post-hook", "etc/initcpio/post/90-chromebook-boot", 0o755),
    ):
        path = MOUNT / destination
        path.parent.mkdir(exist_ok=True, parents=True)
        shutil.copyfile(HERE / source, path)
        path.chmod(mode)
    (MOUNT / "usr/local/bin").mkdir(parents=True, exist_ok=True)
    (MOUNT / "usr/local/bin/chromebook-boot").symlink_to("../lib/chromebook-boot/boot.py")
    (MOUNT / "etc/chromebook-boot.json").write_text(json.dumps(cfg, indent=2) + "\n")
    dropin = MOUNT / "etc/mkinitcpio.conf.d"
    dropin.mkdir(exist_ok=True)
    (dropin / "90-chromebook.conf").write_text(
        'MODULES+=(xhci_pci? xhci_hcd? usb_storage? uas? sd_mod? mmc_block? '
        'sdhci? sdhci_pci? sdhci_acpi? nvme? ext4?)\n')
    chroot("mkinitcpio", "-p", "linux")


def activate(disk, root):
    chroot("/usr/local/bin/chromebook-boot", "verify")
    rows = inventory()
    _, part = layout(rows, storage.disk_for(rows, disk))
    require(part["partuuid"] == root["partuuid"], "Root identity changed")
    chroot("cgpt", "add", "-i", "1", "-P", "10", "-S", "1", "-T", "0", disk["path"])
    for flag, expected in (("-P", "10"), ("-S", "1"), ("-T", "0")):
        require(read("arch-chroot", MOUNT, "cgpt", "show", "-i", "1", flag, disk["path"]) == expected,
                "Could not confirm boot attributes")


def preflight():
    for cmd in ("sfdisk", "udevadm", "mkfs.ext4", "arch-chroot", "pacman",
                "losetup", "findmnt", "lsblk", "mount", "umount", "curl"):
        require(shutil.which(cmd), f"Missing {cmd}")
    adapter.compatibility()
    files = packages()
    cfg = boards.detect(HERE / "boards.ini")
    vendor = Path("/proc/cpuinfo").read_text()
    require("GenuineIntel" in vendor or "AuthenticAMD" in vendor, "Unknown CPU")
    ucode = "intel-ucode" if "GenuineIntel" in vendor else "amd-ucode"
    print(f"Board {cfg['board']} • load {cfg['start']:#x} • limit {cfg['limit'] >> 20} MiB")
    print("Available memory", next(l for l in Path("/proc/meminfo").read_text().splitlines()
                                   if l.startswith("MemAvailable:")))
    run("curl", "-qfsSL", "--max-time", "20", "-o", "/dev/null", "https://archlinux.org/")
    return cfg, ucode, files


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true", help="Preview the target without writing")
    parser.add_argument("--recover", choices=("verify", "rebuild", "restore"),
                        help="Use a trusted existing installation without partitioning")
    args = parser.parse_args()
    require(os.geteuid() == 0 and platform.machine() == "x86_64" and
            Path("/run/archiso").is_dir(), "Run as root in x86_64 Archiso")
    os.umask(0o022)
    check_mount()
    if not args.recover:
        cfg, ucode, files = preflight()
    rows = inventory()
    disk = select(rows)
    if not disk:
        return
    if args.recover:
        storage.check_unused(rows, disk)
        _, root = layout(rows, disk)
        print("Recovery runs programs from the selected system as root. Only use your trusted installation.")
        if args.dry_run or not confirm("RECOVER", disk):
            return
        with mounted(disk, root):
            if args.recover == "rebuild":
                chroot("mkinitcpio", "-p", "linux")
            else:
                chroot("/usr/local/bin/chromebook-boot", args.recover)
            if args.recover != "verify":
                activate(disk, root)
        return
    storage.live_safety(rows, disk)
    print("GPT • 1 GiB ChromeOS kernel • remaining space ext4 / • stock linux")
    if args.dry_run:
        print("Preview finished. No disks modified.")
        return
    run("pacman", "-Sy")
    install = adapter.configure(MOUNT, ucode)
    if not install:
        return
    print("ALL data on this disk will be erased, including any ChromeOS installation.\n"
          "Keep Developer Mode enabled. Back up your data and prepare recovery media first.")
    if not confirm("ERASE", disk):
        return
    check_mount()
    kernel, root = storage.partition(disk)
    cfg.update(kernel=kernel["partuuid"], root=root["partuuid"])
    with mounted(disk, root):
        install()
        deploy(cfg, files)
        activate(disk, root)
    print("Verified and unmounted. Remove Submarine. Keep the target connected.\n"
          "Choose external boot (Ctrl+U) for USB/SD or internal boot (Ctrl+D) for internal storage.")
    if input("Reboot now? [y/N] ").lower() == "y":
        run("systemctl", "reboot")


if __name__ == "__main__":
    try:
        main()
    except (EOFError, KeyboardInterrupt):
        sys.exit("Interrupted. Check the target before rebooting.")
    except (OSError, RuntimeError, ValueError, KeyError, ImportError, subprocess.CalledProcessError) as err:
        sys.exit(f"Stopped: {err}")
