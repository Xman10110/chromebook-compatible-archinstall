"""Linux recovery media builder. Preserve partition-relative Archiso filesystems."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import zipfile

from common import GIB, KERNEL, children, device_id, inventory, read, require, run, unique
import storage

M = 1 << 20
FLAGS = 0x11F000000000000
LABEL = "ARCH_BACKUP"


def obtain(value, expected, temp):
    if value.startswith("https://"):
        require(expected, "Downloads require a trusted SHA-256 digest")
        run("curl", "-qfSL", "--proto", "=https", "--proto-redir", "=https",
            "--retry", "3", "-o", temp, value)
        path = temp
    else:
        path = Path(value).resolve(strict=True)
    require(path.is_file(), "Expected a regular source file")
    with path.open("rb") as f:
        digest = hashlib.file_digest(f, "sha256").hexdigest()
    if expected:
        require(expected.lower() == digest, f"SHA-256 mismatch for {path}")
    print(f"{path.name} SHA-256 {digest}")
    return path


def submarine(path, work):
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as archive:
            entry = unique([e for e in archive.infolist() if e.filename.endswith(".kpart")],
                           "Expected one x86_64 .kpart in the ZIP")
            require(entry.file_size <= 16*M, "Submarine archive entry too large")
            path = work / "submarine.kpart"
            path.write_bytes(archive.read(entry))
    with path.open("rb") as stream:
        require(stream.read(8) == b"CHROMEOS" and 65536 < path.stat().st_size <= 16*M,
                "Need an x86_64 Submarine .kpart up to 16 MiB")
    return path


def probe(path, start, size, key):
    return read("blkid", "-p", "-O", str(start), "-S", str(size), "-o", "value", "-s", key, path)


def check_contents(iso, uuid):
    names = {n.removeprefix("./") for n in read("bsdtar", "-tf", iso).splitlines()}
    require({"arch/boot/x86_64/vmlinuz-linux", "arch/boot/x86_64/initramfs-linux.img",
             "arch/x86_64/airootfs.sfs"}.issubset(names), "Missing x86_64 Archiso boot files")
    entries = [n for n in names if n.startswith("loader/entries/") and n.endswith(".conf")]
    require(any(f"archisosearchuuid={uuid}" in read("bsdtar", "-xOf", iso, entry)
                for entry in entries), "Archiso loader entry does not match the data partition UUID")


def inspect_iso(iso):
    table = json.loads(read("sfdisk", "--json", iso))["partitiontable"]
    require(table["sectorsize"] == 512, "Expected 512-byte Archiso sectors")
    found = {}
    for p in table["partitions"]:
        start, size = p["start"] * 512, p["size"] * 512
        require(start > 0 and size > 0 and start + size <= iso.stat().st_size, "Bad ISO partition bounds")
        try:
            kind = probe(iso, start, size, "TYPE")
        except subprocess.CalledProcessError:
            continue
        if kind in ("iso9660", "vfat"):
            label = probe(iso, start, size, "LABEL")
            require(kind not in found and label.startswith("ARCH"), "Unexpected Archiso layout")
            found[kind] = (start, size, probe(iso, start, size, "UUID"))
    require(set(found) == {"iso9660", "vfat"}, "Need partition-relative Archiso and EFI filesystems")
    iso_part, efi = found["iso9660"], found["vfat"]
    require(iso_part[0]+iso_part[1] <= efi[0] or efi[0]+efi[1] <= iso_part[0],
            "Overlapping ISO partitions")
    return iso_part, efi


def make_table(template, size, sources):
    start = 2048
    lines = ["label: gpt", "unit: sectors"]
    for kind, label, count in (("linux", "ArchISO", sources[0][1]//512),
                               ("uefi", "ArchISO-EFI", sources[1][1]//512),
                               (KERNEL, "Submarine", 32768)):
        fields = f"start={start}, size={count}, type={kind}, name={label}"
        if kind == KERNEL:
            fields += ', attrs="48 49 50 51 52 56"'
        lines.append(fields)
        start += ((count + 2047)//2048)*2048
    require(size - start*512 > GIB, "Insufficient space for recovery partition")
    lines.append(f"start={start}, type=linux, name={LABEL}")
    with template.open("xb") as f:
        f.truncate(size)
    run("sfdisk", "--quiet", template, input="\n".join(lines)+"\n", text=True)
    return verify_gpt(template)


def verify_gpt(path):
    run("sfdisk", "--verify", path)
    table = json.loads(read("sfdisk", "--json", path))["partitiontable"]
    parts = table["partitions"]
    require(table["label"] == "gpt" and len(parts)==4 and parts[2]["type"].lower()==KERNEL,
            "Unexpected GPT")
    with open(path, "rb") as f:
        f.seek(1024 + 2*128 + 48)
        require(int.from_bytes(f.read(8), "little") == FLAGS, "Invalid Submarine boot attributes")
    return parts


def copy_region(source, dest, offset, target, length, verify):
    source.seek(offset)
    dest.seek(target)
    while length:
        data = source.read(min(4*M, length))
        require(data, "Short source file")
        if verify:
            require(data == dest.read(len(data)), "USB readback mismatch")
        else:
            require(dest.write(data) == len(data), "Short USB write")
        length -= len(data)


def populate(dest, template, parts, sources, iso, kernel):
    size = template.stat().st_size
    regions = [(template, 0, 0, M), (template, size-M, size-M, M)]
    for part, (offset, length, _) in zip(parts, sources):
        regions.append((iso, offset, part["start"]*512, length))
    length = kernel.stat().st_size
    require(length <= 16*M, "Submarine exceeds partition")
    regions.append((kernel, 0, parts[2]["start"]*512, length))
    dest.seek(parts[2]["start"]*512 + length)
    dest.write(bytes(16*M-length))
    dest.seek(parts[3]["start"]*512)
    dest.write(bytes(4*M))
    for verify in (False, True):
        for path, offset, target, count in regions:
            with path.open("rb") as src:
                copy_region(src, dest, offset, target, count, verify)
        dest.flush()
        os.fsync(dest.fileno())


def verify_media(path, parts, sources):
    observed = verify_gpt(path)
    require(all(a[k] == b[k] for a,b in zip(observed, parts)
                for k in ("uuid", "start", "size", "type")), "USB partitions changed")
    for p, (_, _, uuid) in zip(parts, sources):
        require(probe(path, p["start"]*512, p["size"]*512, "UUID") == uuid,
                "USB filesystem UUID mismatch")


def provision(folder, launcher):
    require(launcher.is_file(), "Use the released USB builder")
    tools = folder / "recovery"
    require(not tools.is_symlink(), "Unexpected recovery symlink")
    tools.mkdir(exist_ok=True)
    target = tools / "launcher"
    if target.exists():
        require(target.is_file() and not target.is_symlink(), "Unsafe launcher path")
        with target.open("rb") as previous:
            require(previous.read(128).startswith(b"#!/usr/bin/env bash\n# Chromebook recovery bundle\n"),
                    "Refusing to replace an unrelated launcher")
    with tempfile.NamedTemporaryFile(dir=tools, delete=False) as tmp:
        with launcher.open("rb") as src:
            shutil.copyfileobj(src, tmp)
        tmp.flush()
        os.fchmod(tmp.fileno(), 0o755)
        os.fsync(tmp.fileno())
    staged = Path(tmp.name)
    require(staged.read_bytes() == launcher.read_bytes(), "Launcher copy failed")
    staged.replace(target)
    os.sync()


def update(folder, disk, launcher, dry):
    rows = inventory()
    current = storage.disk_for(rows, disk)
    parts = sorted(children(rows, current), key=lambda p:p["partn"] or 0)
    require(len(parts)==4 and [p["partn"] for p in parts]==[1,2,3,4] and
            parts[0]["fstype"]=="iso9660" and parts[1]["fstype"]=="vfat" and
            parts[2]["parttype"]==KERNEL and parts[3]["label"]==LABEL and
            parts[3]["fstype"]=="ext4" and folder.is_mount() and
            device_id(folder.stat().st_dev)==parts[3]["maj:min"],
            "Expected the mounted ARCH_BACKUP partition of this recovery USB")
    verify_gpt(disk["path"])
    if not dry:
        provision(folder, launcher)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("disk", help="Whole USB device, e.g. /dev/sdb")
    parser.add_argument("--update", type=Path, metavar="MOUNT", help="Refresh tools only")
    for key in ("iso", "submarine"):
        parser.add_argument("--"+key, help="Local file or HTTPS URL")
        parser.add_argument("--"+key+"-sha256")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    require(os.geteuid()==0, "Run USB builder as root")
    rows = inventory()
    disk = unique([d for d in rows if d["path"]==args.disk and d["type"]=="disk"
                   and d["tran"]=="usb" and d["log-sec"]==512 and d["disk-seq"]], "Expected USB disk")
    print(disk["path"], repr(disk["model"]), repr(disk["serial"]), disk["size"]/GIB, "GiB")
    launcher = Path(os.environ["RECOVERY_SCRIPT"]).resolve(strict=True)
    if args.update:
        require(not (args.iso or args.submarine), "Update only replaces recovery tools")
        update(args.update.resolve(strict=True), disk, launcher, args.dry_run)
        print("Update preview passed" if args.dry_run else "Updated recovery/launcher only")
        return
    require(args.iso and args.submarine, "Supply --iso and --submarine or use --update")
    for tool in ("bsdtar","blkid","lsblk","sfdisk","mkfs.ext4","blockdev","udevadm","mount","umount","wipefs"):
        require(shutil.which(tool), f"Missing {tool}")
    storage.idle(rows, disk, live=False)
    with tempfile.TemporaryDirectory() as temp:
        work = Path(temp)
        iso = obtain(args.iso, args.iso_sha256, work/"arch.iso")
        kernel = submarine(obtain(args.submarine, args.submarine_sha256, work/"download"), work)
        sources = inspect_iso(iso)
        check_contents(iso, sources[0][2])
        template = work/"gpt"
        parts = make_table(template, disk["size"], sources)
        print("Archiso + EFI + Submarine + %.2f GiB ARCH_BACKUP" % (parts[3]["size"]*512/GIB))
        if args.dry_run:
            return
        token = "ERASE "+disk["path"]
        require(input(f"ALL DATA will be lost. Type {token} > ") == token, "Cancelled")
        with storage.locked_disk(disk, write=True, live=False) as dest:
            populate(dest, template, parts, sources, iso, kernel)
        storage.rescan(disk)
        verify_media(disk["path"], parts, sources)
        rows = inventory()
        storage.check_unused(rows, storage.disk_for(rows, disk))
        last = unique([p for p in children(rows,disk) if p["partn"]==4 and
                       p["partuuid"]==parts[3]["uuid"].lower()], "Unexpected backup partition")
        path = Path("/dev/disk/by-partuuid", last["partuuid"])
        require(str(path.resolve(strict=True))==last["path"], "Backup partition changed")
        run("wipefs", "-a", path)
        run("mkfs.ext4", "-m", "0", "-L", LABEL, path)
        run("udevadm", "settle")
        mount = Path(tempfile.mkdtemp(dir="/run"))
        # Never recursively clean a temporary directory that might remain mounted.
        run("mount", "-t", "ext4", "-o", "nosuid,nodev,noexec", path, mount)
        try:
            update(mount, disk, launcher, False)
        finally:
            run("umount", mount)
            mount.rmdir()
    print("Recovery USB verified. Launch recovery/launcher with bash from Archiso.")


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, EOFError, OSError, RuntimeError, ValueError, KeyError,
            subprocess.CalledProcessError, zipfile.BadZipFile) as error:
        sys.exit(f"USB preparation stopped: {error}")
