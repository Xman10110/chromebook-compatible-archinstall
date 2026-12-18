from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "installer"))
import boards
import boot
import common
import install
import storage


def disk_rows(disk="/dev/mmcblk0"):
    base = {"path": disk, "type": "disk", "pkname": None, "model": "Test",
            "serial": "123", "tran": None, "ro": False, "mountpoints": [None],
            "partuuid": None, "pttype": "gpt", "size": 32 * common.GIB,
            "maj:min": "179:0", "disk-seq": 21, "log-sec": 512, "fstype": None, "label": None}
    prefix = disk + ("p" if disk[-1].isdigit() else "")
    return [base, *[dict(base, path=prefix+str(i), pkname=disk, type="part", partn=i,
                         partuuid=f"uuid{i}", parttype=guid, size=i*common.GIB,
                         fstype="ext4" if i == 2 else None, **{"maj:min": f"179:{i}"})
                    for i, guid in enumerate((common.KERNEL, common.LINUX), 1)]]


class StorageTests(unittest.TestCase):
    def test_devices(self):
        for path in ("/dev/sdc", "/dev/mmcblk0", "/dev/nvme2n1"):
            rows = disk_rows(path)
            storage.check_unused(rows, rows[0])
            self.assertEqual(common.layout(rows, rows[0]), tuple(rows[1:]))
            self.assertEqual(common.boot_target(rows, {"root": "uuid2", "kernel": "uuid1"},
                                                "179:2"), tuple(rows[:2]))

    def test_reject(self):
        for change in ({"mountpoints": ["/run/archiso/bootmnt"]}, {"mountpoints": ["[SWAP]"]},
                       {"ro": True}, {"type": "crypt"}):
            rows = disk_rows()
            rows[2].update(change)
            with self.assertRaises(RuntimeError):
                storage.check_unused(rows, rows[0])
        rows = disk_rows()
        with self.assertRaises(RuntimeError):
            storage.disk_for(rows, dict(rows[0], **{"disk-seq": 78}))
        with self.assertRaises(RuntimeError):
            common.boot_target(rows, {"root": "uuid2", "kernel": "other"}, "179:2")
        with self.assertRaises(RuntimeError):
            common.layout(rows + [dict(rows[1], pkname="/dev/sda")], rows[0])

    def test_cancel(self):
        with patch("builtins.input", return_value="ERASE /dev/sda"), redirect_stdout(io.StringIO()):
            self.assertFalse(install.confirm("ERASE", disk_rows()[0]))
        with patch("builtins.input", return_value=""), redirect_stdout(io.StringIO()):
            self.assertIsNone(install.select(disk_rows()))

    def test_gpt_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            image = Path(tmp) / "test.img"
            with image.open("wb") as f:
                f.truncate(4 * common.GIB)
                subprocess.run(["sfdisk", "--lock=yes", "--wipe=always", "--wipe-partitions=always",
                                f"/proc/self/fd/{f.fileno()}"], input=storage.TABLE, text=True,
                               pass_fds=(f.fileno(),), check=True, stdout=subprocess.DEVNULL)
            gpt = json.loads(common.read("sfdisk", "--json", image))["partitiontable"]
            kernel, root = gpt["partitions"]
            self.assertEqual(kernel["size"] * gpt["sectorsize"], common.GIB)
            self.assertEqual(kernel["type"].lower(), common.KERNEL)
            self.assertEqual(root["type"].lower(), common.LINUX)
            self.assertNotIn("attrs", kernel)
            subprocess.run(["sfdisk", "--verify", image], check=True, stdout=subprocess.DEVNULL)

    def test_board(self):
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "boards.ini"
            file.write_text("""[boards/amd64]
arch=amd64
image-format=zimage
[boards/amd64/jasperlake]
image-start-address=0x100000
[boards/amd64/jasperlake/dedede]
image-max-size=512 MiB
codename=dedede
[boards/amd64/jasperlake/dedede/galtic]
codename=galtic
""")
            result = boards.resolve(file, {"dedede", "galtic"})
            self.assertEqual(result["limit"], 512 << 20)
            self.assertEqual(result["start"], 1 << 20)
            with self.assertRaises(RuntimeError):
                boards.resolve(file, {"unknown"})


class UpdateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        self.device = self.enterContext((self.state / "disk").open("w+b"))
        self.enterContext(patch.object(boot, "STATE", self.state))
        self.validator = self.enterContext(patch.object(boot, "run"))
        self.cfg = {"limit": 1024}

    def rebuild(self, data):
        def pack(path, cfg):
            path.write_bytes(data)
            boot.validate(path, cfg["limit"])
        with patch.object(boot, "pack", pack):
            boot.update(self.device, self.cfg, "rebuild")

    def test_cycle(self):
        self.rebuild(b"first")
        self.rebuild(b"second")
        boot.update(self.device, self.cfg, "verify")
        boot.update(self.device, self.cfg, "restore")
        self.device.seek(0)
        self.assertEqual(self.device.read(5), b"first")

    def test_invalid_image(self):
        self.rebuild(b"good")
        with self.assertRaises(RuntimeError):
            self.rebuild(b"x"*1025)
        self.validator.side_effect = subprocess.CalledProcessError(1, ["futility"])
        with self.assertRaises(subprocess.CalledProcessError):
            self.rebuild(b"bad")
        self.device.seek(0)
        self.assertEqual(self.device.read(), b"good")

    def test_interrupted(self):
        self.rebuild(b"good")
        self.device.seek(0)
        self.device.write(b"X")
        with self.assertRaises(RuntimeError):
            boot.update(self.device, self.cfg, "verify")
        boot.update(self.device, self.cfg, "restore")
        boot.update(self.device, self.cfg, "verify")

    def test_hook_ignores_fallback(self):
        subprocess.run(["bash", ROOT / "installer/post-hook", "/boot/vmlinuz-linux",
                        "/boot/initramfs-linux-fallback.img"], check=True)


if __name__ == "__main__":
    unittest.main()
