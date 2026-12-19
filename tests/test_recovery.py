import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch, Mock
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "installer"))

import diagnostics
import imaging
import install
import storage
import usb
from common import GIB


class Temp(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(redirect_stderr(io.StringIO()))


class ImageTests(Temp):
    def setUp(self):
        super().setUp()
        self.board = "boards/amd64/jasperlake/dedede"
        self.data = b"start" + bytes(4 << 20) + os.urandom(8192)
        self.disk = {"size": len(self.data), "log-sec": 512, "path": "/dev/mmcblk1", "model": "test", "serial": "test"}
        self.source = self.folder / "source"
        self.source.write_bytes(self.data)

    def save(self):
        with self.source.open("rb") as f:
            return imaging.backup(f, self.folder, self.disk, self.board, {"label": "gpt"})

    def test_roundtrip(self):
        image = self.save()
        other = self.save()
        self.assertNotEqual(image, other)
        self.assertTrue((image.parent / "partitions.json").exists())
        meta = imaging.metadata(image, self.disk, self.board)
        target = self.folder / "target"
        with imaging.checked(image, len(self.data), meta) as src, target.open("w+b") as dst:
            imaging.restore(src, dst, len(self.data))
        self.assertEqual(target.read_bytes(), self.data)

    def test_legacy(self):
        original = self.save()
        image = self.folder / "arch-dedede.img.zst"
        image.write_bytes(original.read_bytes())
        digest = hashlib.sha256(image.read_bytes()).hexdigest()
        Path(str(image)+".sha256").write_text(f"{digest}  {image.name}\n")
        self.assertIsNone(imaging.metadata(image, self.disk, self.board))
        with imaging.checked(image, len(self.data), None):
            pass

    def test_bad_hardware(self):
        image = self.save()
        for disk, board in [(self.disk, "other"), (dict(self.disk, size=42), self.board),
                            (dict(self.disk, **{"log-sec": 4096}), self.board)]:
            with self.assertRaises(RuntimeError):
                imaging.metadata(image, disk, board)

    def test_corruption_truncation_and_length(self):
        image = self.save()
        for size in [len(self.data)-1, len(self.data)+1]:
            with self.assertRaises(RuntimeError), imaging.checked(image, size, None):
                self.fail("Wrong disk size accepted")
        image.write_bytes(image.read_bytes()[:-2])
        with self.assertRaisesRegex(RuntimeError,"checksum"), imaging.checked(image,len(self.data),None):
            self.fail("Corrupt backup accepted")
        digest = hashlib.sha256(image.read_bytes()).hexdigest()
        Path(str(image)+".sha256").write_text(f"{digest}  {image.name}\n")
        with self.assertRaises(RuntimeError), imaging.checked(image,len(self.data),None):
            self.fail("Truncated zstd accepted")

    def test_insufficient_space(self):
        with patch("shutil.disk_usage", return_value=Mock(free=0)), self.assertRaises(RuntimeError):
            self.save()
        self.assertFalse(list(self.folder.glob("*.partial")))

    def test_interrupted_backup(self):
        with patch.object(imaging, "unpack", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.save()
        partial, = self.folder.glob("*.partial")
        with self.assertRaises(RuntimeError):
            imaging.metadata(partial / "disk.img.zst", self.disk, self.board)

    def test_same_disk(self):
        rows = [{"maj:min": imaging.device_id(self.folder.stat().st_dev), "type":"part",
                 "pkname": self.disk["path"], "fstype": "ext4"}]
        with self.assertRaises(RuntimeError):
            imaging.separate(rows, self.disk, self.folder)

    def test_cancel_and_dry_run(self):
        image = self.save()
        with patch.object(install.boards, "detect", return_value={"board":self.board}), \
                patch.object(imaging, "separate"), patch.object(storage, "live_safety"), \
                patch.object(storage, "locked_disk") as write, patch("builtins.input",return_value="no") as ask:
            for dry in (True, False):
                install.image_task("restore_disk", image, [], self.disk, dry)
            write.assert_not_called()
            ask.assert_called_once()

    def test_failed_readback(self):
        with self.assertRaises(RuntimeError):
            imaging.transfer(io.BytesIO(b"foo"), 3, "readback", compare=io.BytesIO(b"bar"))


class UsbTests(Temp):
    def test_multiple_layouts(self):
        for i, (start, count) in enumerate(((64, 1024), (2048, 5120))):
            with self.subTest(start=start):
                iso = self.folder/f"iso-{i}"
                with iso.open("wb") as stream:
                    stream.truncate(16 << 20)
                table = f"label: dos\nstart={start},size={count},type=83\nstart=8192,size=1024,type=ef\n"
                subprocess.run(["sfdisk","--quiet",iso],input=table,text=True,check=True)
                # Only the ISO and FAT superblock probes are mocked.
                with patch.object(usb, "probe", side_effect=["iso9660","ARCH_TEST","uuid1",
                                                            "vfat","ARCHISO_EFI","uuid2"]):
                    sources = usb.inspect_iso(iso)
                self.assertEqual(sources[0][:2], (start*512, count*512))
                kernel = self.folder/"test.kpart"
                kernel.write_bytes(b"CHROMEOS"+bytes(65536))
                usb.submarine(kernel, self.folder)
                template = self.folder / f"table{i}"
                parts = usb.make_table(template, 8*GIB, sources)
                disk = self.folder / "test.img"
                with disk.open("w+b") as dest:
                    dest.truncate(8*GIB)
                    usb.populate(dest, template, parts, sources, iso, kernel)
                with patch.object(usb,"probe",side_effect=["uuid1","uuid2"]):
                    usb.verify_media(disk, parts, sources)
                self.assertEqual(parts[0]["size"], count)
                self.assertEqual(parts[2]["size"], 32768)

    def test_download_guard(self):
        with self.assertRaises(RuntimeError):
            usb.obtain("https://example.org/file", None, self.folder/"download")
        archive = self.folder / "kernel.zip"
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr("submarine.kpart", b"CHROMEOS"+bytes(65536))
        with self.assertRaises(RuntimeError):
            usb.obtain(str(archive), "wrong", self.folder/"download")
        self.assertEqual(usb.submarine(archive,self.folder).stat().st_size,65544)

    def test_refresh_preserves_backup(self):
        launcher = self.folder/"recovery.sh"
        backup = self.folder/"arch-dedede.img.zst"
        backup.write_bytes(b"keep")
        with patch("os.sync"):
            for v in ("first","second"):
                launcher.write_text("#!/usr/bin/env bash\n# Chromebook recovery bundle\n"+v)
                usb.provision(self.folder, launcher)
                self.assertEqual((self.folder/"recovery/launcher").read_bytes(),launcher.read_bytes())
        self.assertEqual(backup.read_bytes(),b"keep")

    def test_offline_release(self):
        import shutil
        shutil.copy(ROOT/"install.sh",self.folder)
        files = self.folder/"build/installer"
        files.mkdir(parents=True)
        for f in (ROOT/"installer").glob("*.py"):
            shutil.copy(f,files)
        (files/"SOURCES").write_text("offline fixture")
        subprocess.run(["bash",ROOT/"scripts/release.sh","https://example.org/test"],
                       cwd=self.folder,check=True,stdout=subprocess.DEVNULL)
        for name, arg, expected in [("recovery.sh","--version","0.2.0"),
                                     ("create-recovery-usb.sh","--help","--submarine")]:
            result = subprocess.check_output(["bash",self.folder/"release"/name,arg],text=True)
            self.assertIn(expected,result)
        launcher = self.folder/"release/recovery.sh"
        script = launcher.read_text()
        marker = "<<'PAYLOAD'\n"
        launcher.write_text(script.replace(marker,marker+"AAAA"))
        result = subprocess.run(["bash",launcher,"--version"],capture_output=True,text=True)
        self.assertNotEqual(result.returncode,0)
        self.assertNotIn("0.2.0",result.stdout)


class DiagnosticsTests(Temp):
    def test_missing_files(self):
        kernel = self.folder/"kernel"
        kernel.touch()
        with patch.object(diagnostics,"inventory",return_value=[]), \
                patch.object(diagnostics,"boot_target",return_value=({"path": "disk"},{"path":kernel})), \
                patch.object(diagnostics,"read",side_effect=["10","1","0"]):
            report = diagnostics.diagnose({"board":"dedede","limit":1024},self.folder,
                                          Mock(side_effect=FileNotFoundError), Mock(return_value=False))
        self.assertTrue(report["checks"]["Boot priority and success"])
        self.assertFalse(report["checks"]["Current image size and signature"])
        self.assertNotIn(str(self.folder),json.dumps(report))


class GuardTests(Temp):
    def test_protect_backup_partition(self):
        disk = {"path":"/dev/sda", "type":"disk", "disk-seq":1, "size":16*GIB,
                "log-sec":512, "ro":False, "mountpoints":[], "pkname":None}
        part = dict(disk, type="part", pkname=disk["path"], path="/dev/sda4", label="ARCH_BACKUP")
        with self.assertRaisesRegex(RuntimeError, "Protected recovery"):
            storage.idle([disk, part],disk,live=False)

    def test_repair_offline(self):
        state = self.folder/"var/lib/chromebook-boot"
        state.mkdir(parents=True)
        cache = state/"current.vboot"
        cache.write_bytes(b"known good")
        pkg = self.folder/"tools.pkg.tar.zst"
        pkg.touch()
        with patch.object(install,"MOUNT",self.folder), patch.object(install,"chroot") as chroot:
            install.deploy({"limit":1024},[pkg],repair=True)
            self.assertEqual(cache.read_bytes(),b"known good")
            self.assertIn("--config",chroot.call_args_list[0].args)
            self.assertNotIn("--needed",chroot.call_args_list[0].args)
            self.assertTrue((self.folder/"usr/local/bin/chromebook-boot").is_file())
            self.assertTrue((self.folder/"usr/local/lib/chromebook-boot/diagnostics.py").exists())
            chroot.side_effect = [None,subprocess.CalledProcessError(1,["futility"]),None]
            install.deploy({"limit":1024},[pkg],repair=True)
            self.assertFalse(cache.exists())
            self.assertEqual(next(state.glob("before-repair-*")).read_bytes(),b"known good")

    def test_changed_input(self):
        image = self.folder/"archive"
        image.write_bytes(b"valid")
        with image.open("rb") as stream:
            stream.verified_stat = os.fstat(stream.fileno())
            image.write_bytes(b"modified")
            with self.assertRaises(RuntimeError):
                imaging.unchanged(stream)

    def test_launcher_conflict(self):
        folder = self.folder/"recovery"
        folder.mkdir()
        (folder/"launcher").write_text("unrelated data")
        with self.assertRaises(RuntimeError):
            usb.provision(self.folder,ROOT/"install.sh")
        self.assertEqual((folder/"launcher").read_text(),"unrelated data")

    def test_sanitized_report(self):
        rows = [dict(path="/dev/mmcblk1", serial="private", size=16*GIB,tran=None)]
        with patch.object(install,"inventory",return_value=rows), \
                patch.object(install.boards,"detect",return_value={"board":"boards/amd64/jasperlake/dedede"}):
            report = install.hardware()
        self.assertNotIn("private",json.dumps(report))
        self.assertTrue(report["tested_family"])
