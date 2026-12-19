"""Whole-device Zstandard images. No input image is executed or mounted."""
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

from common import VERSION, device_id, require, unique

CHUNK = 4 << 20


def separate(rows, disk, path):
    number = device_id(path.stat().st_dev)
    part = unique([r for r in rows if r["maj:min"] == number],
                  "Store backups on a mounted physical partition")
    require(part["type"] == "part" and part["pkname"] and part["pkname"] != disk["path"]
            and part["fstype"] in ("ext4", "exfat", "xfs", "ntfs", "ntfs3"),
            "Use a different physical disk with an ext4, XFS, NTFS or exFAT partition")
    require(any(r["path"] == part["pkname"] and r["type"] == "disk" for r in rows),
            "Cannot identify backup disk")


def capacity(folder, size):
    # zstd bound plus room for metadata. Avoid discovering ENOSPC late.
    require(shutil.disk_usage(folder).free >= size + size // 128 + (16 << 20),
            "Need room for the entire uncompressed disk plus a safety margin")


def transfer(source, size, phase, *, dest=None, compare=None):
    count = 0
    tick = 0
    while data := source.read(CHUNK):
        count += len(data)
        require(count <= size, "Image is larger than the destination")
        if dest is not None:
            require(dest.write(data) == len(data), "Short write")
        if compare is not None:
            require(compare.read(len(data)) == data, f"{phase} failed near byte {count}")
        if time.monotonic() >= tick:
            print(f"\r{phase} {count/size:6.1%} ({count >> 20} MiB)", file=sys.stderr, end="", flush=True)
            tick = time.monotonic() + 1
    require(count == size, f"Short stream ({count} of {size} bytes)")
    print(f"\r{phase} 100% ({size >> 20} MiB)", file=sys.stderr)


def digest(stream):
    stream.seek(0)
    result = hashlib.file_digest(stream, "sha256").hexdigest()
    stream.seek(0)
    return result


def unpack(stream, size, phase, **kwargs):
    stream.seek(0)
    with subprocess.Popen(["zstd", "-qdc"], stdin=stream, stdout=subprocess.PIPE) as proc:
        with proc.stdout:
            transfer(proc.stdout, size, phase, **kwargs)
        require(proc.wait() == 0, "Invalid or truncated Zstandard stream")


def metadata(image, disk, board):
    require(image.is_file() and image.name.endswith(".img.zst") and
            not image.parent.name.endswith(".partial"), "Select a completed .img.zst backup")
    path = image.parent / "metadata.json"
    if image.name == "disk.img.zst" or path.exists():
        meta = json.loads(path.read_text())
        require(meta["format"] == 1 and meta["board"] == board and meta["size"] == disk["size"]
                and meta["sector"] == disk["log-sec"], "Backup board or disk geometry mismatch")
        return meta
    return None


@contextmanager
def checked(image, size, meta):
    checksum = Path(str(image) + ".sha256").read_text().strip().split(maxsplit=1)
    require(len(checksum) == 2 and checksum[1].lstrip("*") == image.name and
            re.fullmatch("[0-9a-f]{64}", checksum[0]), "Expected one matching SHA-256 record")
    with image.open("rb") as stream:
        stream.verified_stat = os.fstat(stream.fileno())
        require(digest(stream) == checksum[0] and (meta is None or meta["sha256"] == checksum[0]),
                "Image checksum mismatch")
        unpack(stream, size, "Checking decompressed size and integrity")
        unchanged(stream)
        yield stream


def unchanged(stream):
    before, after = stream.verified_stat, os.fstat(stream.fileno())
    require(before.st_mtime_ns == after.st_mtime_ns and before.st_ctime_ns == after.st_ctime_ns
            and before.st_size == after.st_size, "Backup changed during verification. Start over.")


def restore(source, target, size):
    target.seek(0)
    unpack(source, size, "Restoring", dest=target)
    target.flush()
    os.fsync(target.fileno())
    target.seek(0)
    unpack(source, size, "Checking restored disk", compare=target)


def backup(source, folder, disk, board, partitions):
    size = disk["size"]
    capacity(folder, size)
    stamp = datetime.now(timezone.utc)
    prefix = board.split("/")[-1] + "-" + stamp.strftime("%Y%m%dT%H%M%SZ-")
    require(re.fullmatch(r"[\w.-]+", prefix), "Invalid board name")
    work = Path(tempfile.mkdtemp(prefix=prefix, suffix=".partial", dir=folder))
    print(f"Writing {work}. Interrupted backups retain the .partial suffix.")
    image = work / "disk.img.zst"
    with image.open("xb") as output:
        with subprocess.Popen(["zstd", "-q", "-T2", "-3", "-c"],
                              stdin=subprocess.PIPE, stdout=output) as proc:
            with proc.stdin:
                transfer(source, size, "Backing up", dest=proc.stdin)
            require(proc.wait() == 0, "Compression failed")
        os.fsync(output.fileno())
    with image.open("rb") as stream:
        checksum = digest(stream)
        source.seek(0)
        unpack(stream, size, "Comparing with source", compare=source)
    meta = dict(format=1, version=VERSION, created=stamp.isoformat(), board=board,
                size=size, sector=disk["log-sec"], sha256=checksum)
    Path(str(image) + ".sha256").write_text(f"{checksum}  {image.name}\n")
    (work / "metadata.json").write_text(json.dumps(meta, indent=2) + "\n")
    (work / "partitions.json").write_text(json.dumps(partitions, indent=2) + "\n")
    for file in work.iterdir():
        with file.open("rb") as f:
            os.fsync(f.fileno())
    final = work.with_suffix("")
    require(not final.exists(), "Backup name collision")
    work.rename(final)
    os.sync()
    return final / image.name
