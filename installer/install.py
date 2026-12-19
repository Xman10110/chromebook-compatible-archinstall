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
import time

import adapter
import boards
import storage
import imaging
from common import (DISK, GIB, VERSION, children, device_id, inventory, layout, read,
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


def deploy(cfg, files, *, repair=False):
    cache = MOUNT / "var/cache/chromebook-boot"
    cache.mkdir(parents=True, exist_ok=True)
    for pkg in files:
        shutil.copyfile(pkg, cache / pkg.name)
    options = ["--needed"]
    if repair:
        # No sync databases, mirrors or dependency downloads during an offline repair.
        (cache / "offline.conf").write_text("[options]\nArchitecture = auto\nLocalFileSigLevel = Optional\n")
        options = ["--config", "/var/cache/chromebook-boot/offline.conf"]
    chroot("pacman", "-U", *options, "--noconfirm",
           *[f"/var/cache/chromebook-boot/{p.name}" for p in files])
    for source, destination, mode in (
        ("common.py", "usr/local/lib/chromebook-boot/common.py", 0o644),
        ("diagnostics.py", "usr/local/lib/chromebook-boot/diagnostics.py", 0o644),
        ("boot.py", "usr/local/lib/chromebook-boot/boot.py", 0o755),
        ("post-hook", "etc/initcpio/post/90-chromebook-boot", 0o755),
    ):
        path = MOUNT / destination
        path.parent.mkdir(exist_ok=True, parents=True)
        shutil.copyfile(HERE / source, path)
        path.chmod(mode)
    (MOUNT / "usr/local/bin").mkdir(parents=True, exist_ok=True)
    link = MOUNT / "usr/local/bin/chromebook-boot"
    if link.is_symlink():
        link.unlink()
    link.symlink_to("../lib/chromebook-boot/boot.py")
    (MOUNT / "etc/chromebook-boot.json").write_text(json.dumps(cfg, indent=2) + "\n")
    dropin = MOUNT / "etc/mkinitcpio.conf.d"
    dropin.mkdir(exist_ok=True)
    (dropin / "90-chromebook.conf").write_text(
        'MODULES+=(xhci_pci? xhci_hcd? usb_storage? uas? sd_mod? mmc_block? '
        'sdhci? sdhci_pci? sdhci_acpi? nvme? ext4?)\n')
    if repair:
        state = MOUNT / "var/lib/chromebook-boot"
        current = state / "current.vboot"
        if current.exists():
            # Leave a valid cache in place so normal update rollback still works.
            try:
                chroot("futility", "vbutil_kernel", "--verify",
                       "/var/lib/chromebook-boot/current.vboot", "--signpubkey",
                       "/usr/share/vboot/devkeys/kernel_subkey.vbpubk")
                valid = 0 < current.stat().st_size <= cfg["limit"]
            except subprocess.CalledProcessError:
                valid = False
            if not valid:
                current.rename(state / f"before-repair-{time.time_ns()}.vboot")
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


def preflight(dry=False):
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
    if not dry:
        run("curl", "-qfsSL", "--max-time", "20", "-o", "/dev/null", "https://archlinux.org/")
    return cfg, ucode, files


def hardware():
    report = {"version": VERSION, "architecture": platform.machine(),
              "memory": Path("/proc/meminfo").read_text().splitlines()[0],
              "disks": [{"bytes": d["size"], "transport": d["tran"] or "local"}
                        for d in inventory() if DISK.fullmatch(d["path"])]}
    try:
        report.update(boards.detect(HERE / "boards.ini"))
        report["tested_family"] = "dedede" in report["board"].split("/")
    except (RuntimeError, KeyError, OSError, ValueError):
        report["board"] = "unrecognized"
    return report


def menu():
    info = hardware()
    print(f"Chromebook Archinstall {VERSION}  •  {info['architecture']}  •  {info['board']}")
    print(info["memory"], " • ", ", ".join(f"{d['bytes']/GIB:.1f} GiB {d['transport']}"
                                          for d in info["disks"]))
    choices = [
        ("install", "Install Arch Linux"),
        ("backup", "Back up an entire disk"),
        ("verify_backup", "Verify a backup against disk size and board"),
        ("restore_disk", "Restore a whole disk (erases target)"),
        ("verify", "Verify installed boot image"),
        ("rebuild", "Rebuild kernel and initramfs"),
        ("restore", "Restore previous kernel only"),
        ("repair", "Reinstall boot tools and rebuild offline"),
        ("diagnose", "Hardware diagnostics"),
        ("boot_diagnose", "Installed boot diagnostics (v0.2+)"),
    ]
    for i, (_, label) in enumerate(choices, 1):
        print(f"  {i:2}. {label}")
    choice = input("Task number (Enter to exit) > ").strip()
    if not choice:
        return None
    require(choice.isdecimal() and 1 <= int(choice) <= len(choices), "Invalid task")
    return choices[int(choice)-1][0]


def image_path(action):
    launcher = Path(os.environ.get("RECOVERY_SCRIPT", "/"))
    base = launcher.parent.parent if launcher.name == "launcher" else Path("/run/backup")
    if action == "backup":
        return Path(input(f"Mounted backup destination [{base}] > ").strip() or base)
    candidates = sorted([*base.glob("*.img.zst"), *base.glob("backups/*/disk.img.zst")])
    candidates = [p for p in candidates if not p.parent.name.endswith(".partial")]
    for i, path in enumerate(candidates, 1):
        print(f" {i}. {str(path)!r}")
    value = input("Backup number or full path to .img.zst > ").strip()
    if value.isdecimal() and 1 <= int(value) <= len(candidates):
        return candidates[int(value)-1]
    require(value.startswith("/"), "Expected an absolute image path")
    return Path(value)


def image_task(action, path, rows, disk, dry):
    require(shutil.which("zstd"), "Missing zstd")
    board = boards.detect(HERE / "boards.ini")["board"]
    path = path.resolve(strict=True)
    if action == "backup":
        require(path.is_dir(), "Expected a mounted backup directory")
        imaging.separate(rows, disk, path)
        storage.live_safety(rows, disk)
        imaging.capacity(path, disk["size"])
        folder = path / "backups"
        require(not folder.is_symlink(), "Unexpected backups symlink")
        print(f"Back up {disk['path']} to {folder}. Includes private files and unused sectors.")
        if dry or not confirm("BACKUP", disk):
            return
        folder.mkdir(mode=0o700, exist_ok=True)
        imaging.separate(inventory(), disk, folder)
        with storage.locked_disk(disk) as stream:
            parts = json.loads(read("sfdisk", "--json", disk["path"]))["partitiontable"]
            result = imaging.backup(stream, folder, disk, board, parts)
        print("Verified backup saved to", result)
        return
    meta = imaging.metadata(path, disk, board)
    if action == "restore_disk":
        imaging.separate(rows, disk, path)
        storage.live_safety(rows, disk)
    if meta is None:
        print("Legacy image. No recorded board identity. Use only a trusted backup of this device.")
    with imaging.checked(path, disk["size"], meta) as source:
        print("Checksum, decompression and exact byte count passed.", path)
        if dry or action == "verify_backup":
            return
        if meta is None:
            require(input(f"Confirm original board by typing {board} > ") == board, "Cancelled")
        print(f"Restore {path} to {disk['path']}. ALL partitions and data on the target will be erased.")
        if not confirm("RESTORE DISK", disk):
            return
        imaging.unchanged(source)
        with storage.locked_disk(disk, write=True) as target:
            imaging.restore(source, target, disk["size"])
    storage.rescan(disk)
    print("Whole-disk restore verified. Shut down and remove recovery media.")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--version", action="version", version=VERSION)
    parser.add_argument("--dry-run", action="store_true", help="Preview without writing to the target")
    parser.add_argument("--report", type=Path, help="New hardware report file for --diagnose")
    task = parser.add_mutually_exclusive_group()
    task.add_argument("--install", action="store_true")
    task.add_argument("--diagnose", action="store_true")
    task.add_argument("--recover", choices=("verify", "rebuild", "restore", "repair", "diagnose"),
                      help="Trusted installation only. Restore here means kernel only.")
    task.add_argument("--backup", type=Path, metavar="MOUNT")
    task.add_argument("--restore-disk", type=Path, metavar="IMAGE")
    task.add_argument("--verify-backup", type=Path, metavar="IMAGE")
    args = parser.parse_args()
    require(os.geteuid() == 0 and platform.machine() == "x86_64" and
            Path("/run/archiso").is_dir(), "Run as root in x86_64 Archiso")
    os.umask(0o022)
    require(not args.report or args.diagnose, "--report requires --diagnose")
    action = next((key for key in ("backup", "restore_disk", "verify_backup", "diagnose", "install")
                   if getattr(args, key)), None)
    if args.recover:
        action = "boot_diagnose" if args.recover == "diagnose" else args.recover
    if not action:
        action = "install" if args.dry_run else menu()
    if not action:
        return
    if action == "diagnose":
        result = json.dumps(hardware(), indent=2)
        print(result)
        if args.report and not args.dry_run:
            with args.report.open("x") as file:
                file.write(result+"\n")
        return
    if action in ("backup", "restore_disk", "verify_backup"):
        os.umask(0o077)
        path = getattr(args, action) or image_path(action)
        print({"backup": "Select source disk", "restore_disk": "Select destination to overwrite",
               "verify_backup": "Select disk for size check only"}[action])
        rows = inventory()
        disk = select(rows)
        if disk:
            image_task(action, path, rows, disk, args.dry_run)
        return
    check_mount()
    if action == "install":
        cfg, ucode, files = preflight(args.dry_run)
    rows = inventory()
    disk = select(rows)
    if not disk:
        return
    if action != "install":
        storage.live_safety(rows, disk)
        kernel, root = layout(rows, disk)
        if action == "repair":
            cfg = boards.detect(HERE / "boards.ini")
            cfg.update(kernel=kernel["partuuid"], root=root["partuuid"])
            files = packages()
        print("Recovery runs programs from the selected system as root. Only use your trusted installation.")
        if args.dry_run or not confirm("RECOVER", disk):
            return
        with mounted(disk, root):
            if action == "repair":
                require((MOUNT / "boot/vmlinuz-linux").is_file(), "Missing stock Linux kernel")
                deploy(cfg, files, repair=True)
            elif action == "rebuild":
                chroot("mkinitcpio", "-p", "linux")
            else:
                chroot("/usr/local/bin/chromebook-boot", "diagnose" if action == "boot_diagnose" else action)
            if action in ("repair", "rebuild", "restore"):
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
