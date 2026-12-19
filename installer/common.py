"""Shared block-device inventory and invariants. Never infer partition paths."""
import json
import os
import re
import subprocess

KERNEL = "fe3a2a5d-4f32-41a7-b725-accc3285a309"
LINUX = "0fc63daf-8483-4772-8e79-3d69d8477de4"
GIB = 1024**3
VERSION = "0.2.0"
DISK = re.compile(r"/dev/(?:sd[a-z]+|mmcblk\d+|nvme\d+n\d+)")


def require(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def run(*args, **kwargs):
    subprocess.run(args, check=True, **kwargs)


def read(*args):
    return subprocess.check_output(args, text=True).strip()


def inventory():
    columns = ("PATH,TYPE,PKNAME,PARTN,PARTUUID,PARTTYPE,SIZE,MODEL,SERIAL,TRAN,"
               "RO,MOUNTPOINTS,FSTYPE,MAJ:MIN,DISK-SEQ,PTTYPE,LABEL,LOG-SEC")
    return json.loads(read("lsblk", "-Jlbpo", columns))["blockdevices"]


def unique(rows, message):
    require(len(rows) == 1, message)
    return rows[0]


def children(rows, disk):
    return [r for r in rows if r["pkname"] == disk["path"]]


def layout(rows, disk):
    parts = children(rows, disk)
    require(len(parts) == 2 and disk["pttype"] == "gpt", "Expected exactly two GPT partitions")
    kernel, root = sorted(parts, key=lambda p: p["partn"] or 0)
    for i, (part, guid) in enumerate(((kernel, KERNEL), (root, LINUX)), 1):
        require(part["type"] == "part" and part["partn"] == i and
                part["parttype"] == guid and part["partuuid"] and not part["ro"],
                f"Unexpected partition {i} on {disk['path']}")
        unique([p for p in rows if p["partuuid"] == part["partuuid"]], "Duplicate PARTUUID")
    require(kernel["size"] == GIB and not any(kernel["mountpoints"]) and
            not children(rows, kernel), "Kernel partition has wrong size or is busy")
    return kernel, root


def device_id(dev):
    return f"{os.major(dev)}:{os.minor(dev)}"


def boot_target(rows, config, root_dev):
    root = unique([r for r in rows if r["maj:min"] == root_dev], "Cannot identify running root")
    disk = unique([r for r in rows if r["path"] == root["pkname"] and r["type"] == "disk"],
                  "Root must be a physical disk partition")
    kernel, expected = layout(rows, disk)
    require(root == expected and root["fstype"] == "ext4" and
            root["partuuid"] == config["root"] and kernel["partuuid"] == config["kernel"],
            "Boot configuration does not match this root and kernel pair")
    return disk, kernel


def exclusive(path, write=False):
    # Linux O_EXCL rejects a block device in use by a filesystem or another holder.
    return os.open(path, os.O_EXCL | (os.O_RDWR if write else os.O_RDONLY))
