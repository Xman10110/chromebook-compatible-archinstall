"""Live environment checks and destructive installation boundary."""
import json
from contextlib import contextmanager
import fcntl
import stat
import os
from pathlib import Path

from common import (DISK, GIB, KERNEL, LINUX, children, device_id, exclusive,
                    inventory, layout, read, require, run, unique)

TABLE = f"""label: gpt
size=1GiB, type={KERNEL}, name=ChromeOS-Kernel
type={LINUX}, name=Arch
"""


def identity(disk):
    return tuple(disk[k] for k in ("path", "maj:min", "disk-seq", "serial", "size", "model"))


def disk_for(rows, original):
    return unique([r for r in rows if identity(r) == identity(original)],
                  "Disk changed or was reconnected. Restart the installer.")


def check_unused(rows, disk):
    require(disk["type"] == "disk" and DISK.fullmatch(disk["path"]) and
            disk["disk-seq"] and disk["log-sec"] == 512 and disk["size"] >= 8 * GIB,
            "Requires a physical disk with 512-byte logical sectors and at least 8 GiB")
    for part in [disk, *children(rows, disk)]:
        require(not part["ro"] and not any(part["mountpoints"]), f"Busy or read-only {part['path']}")
        if part != disk:
            require(part["type"] == "part" and not children(rows, part),
                    f"Active storage dependency on {part['path']}")


def idle(rows, disk, live=True):
    check_unused(rows, disk)
    devices = [disk, *children(rows, disk)]
    require(not any(p.get("label") == "ARCH_BACKUP" for p in devices),
            "Protected recovery disk. Use the USB builder --update to refresh its launcher.")
    numbers = {p["maj:min"] for p in devices}
    for p in devices:
        holders = Path("/sys/dev/block", p["maj:min"], "holders")
        require(not any(holders.iterdir()), f"Device has holders: {p['path']}")
    for line in Path("/proc/swaps").read_text().splitlines()[1:]:
        info = os.stat(line.split()[0])
        require(device_id(info.st_rdev or info.st_dev) not in numbers, "Target contains swap")
    if live:
        check_live_image(rows, devices, numbers)
    else:
        check_loops(numbers)


def live_safety(rows, disk):
    idle(rows, disk)
    os.close(exclusive(disk["path"]))


def partition(original):
    rows = inventory()
    disk = disk_for(rows, original)
    live_safety(rows, disk)
    path = disk["path"]
    # Pin the open device across the destructive operation, including hot unplug.
    fd = os.open(path, os.O_RDONLY)
    try:
        require(device_id(os.fstat(fd).st_rdev) == disk["maj:min"], "Target disappeared")
        disk_for(inventory(), original)
        run("sfdisk", "--lock=yes", "--wipe=always", "--wipe-partitions=always",
            f"/proc/self/fd/{fd}", input=TABLE, text=True, pass_fds=(fd,))
    finally:
        os.close(fd)
    run("udevadm", "settle")
    rows = inventory()
    kernel, root = layout(rows, disk_for(rows, original))
    check_unused(rows, disk_for(rows, original))
    target = Path("/dev/disk/by-partuuid", root["partuuid"])
    require(str(target.resolve(strict=True)) == root["path"], "Root link changed")
    run("mkfs.ext4", "-L", "Arch", target)
    run("udevadm", "settle")
    return kernel, root


def check_loops(numbers):
    loops = json.loads(read("losetup", "-J", "-l", "-O", "NAME,BACK-FILE,BACK-MAJ:MIN"))["loopdevices"]
    require(all(loop["back-maj:min"] and loop["back-maj:min"] not in numbers for loop in loops),
            "Disk backs an active loop device or unknown storage")
    return loops


def check_live_image(rows, devices, numbers):
    # Find the actual lower layer of the live overlay, even after boot media removal.
    options = read("findmnt", "-nro", "OPTIONS", "-T", "/")
    lower = next((v[9:] for v in options.split(",") if v.startswith("lowerdir=")), "")
    require(lower.startswith("/run/archiso/") and ":" not in lower,
            "Cannot prove this is a supported Archiso overlay")
    source = read("findmnt", "-nro", "SOURCE", "-T", lower)
    loops = check_loops(numbers)
    live = unique([l for l in loops if l["name"] == source], "Cannot identify Archiso loop")
    backing = live["back-file"]
    require(backing and Path(backing).is_file() and
            device_id(os.stat(backing).st_dev) == live["back-maj:min"],
            "Cannot verify the Archiso backing file")
    ram = read("findmnt", "-nro", "FSTYPE", "-T", backing) in ("tmpfs", "ramfs")
    if not ram:
        require(any(p["maj:min"] == live["back-maj:min"] and p["maj:min"] not in numbers
                    for p in rows), "Cannot identify separate live media. Boot with copytoram=y.")
        require(not any(p["fstype"] == "iso9660" or (p["label"] or "").startswith("ARCH_")
                        for p in devices), "Boot with copytoram=y to reuse ISO media")
    print("Live image verified in RAM" if ram else "Using separate live media")


@contextmanager
def locked_disk(original, *, write=False, live=True):
    """Take exclusive ownership and check the same disk is still attached."""
    rows = inventory()
    disk = disk_for(rows, original)
    idle(rows, disk, live)
    with os.fdopen(exclusive(disk["path"], write), "r+b" if write else "rb") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        info = os.fstat(stream.fileno())
        require(stat.S_ISBLK(info.st_mode) and device_id(info.st_rdev) == disk["maj:min"]
                and stream.seek(0, 2) == disk["size"], "Disk identity or size changed")
        disk_for(inventory(), original)
        stream.seek(0)
        yield stream


def rescan(disk):
    disk_for(inventory(), disk)
    run("blockdev", "--rereadpt", disk["path"])
    run("udevadm", "trigger", "--action=change", "/sys/dev/block/" + disk["maj:min"])
    run("udevadm", "settle")
    disk_for(inventory(), disk)
