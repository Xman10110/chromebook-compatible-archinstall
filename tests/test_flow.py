import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "installer"))
import adapter
import storage


class LiveTests(unittest.TestCase):
    def test_backing_check(self):
        with TemporaryDirectory() as work:
            image = Path(work, "airootfs.sfs")
            image.touch()
            number = storage.device_id(image.stat().st_dev)
            loop = {"name": "/dev/loop0", "back-file": str(image), "back-maj:min": number}
            rows = [{"maj:min": number}]
            for fs, target, iso, accepted in (
                ("tmpfs", "8:0", True, True),
                ("tmpfs", number, True, False),
                ("iso9660", "8:0", True, False),
                ("iso9660", "8:0", False, True),
                ("iso9660", number, False, False),
            ):
                devices = [{"fstype": "iso9660" if iso else "ext4", "label": None}]
                with self.subTest(fs=fs, target=target, iso=iso), patch.object(
                    storage, "read", side_effect=["rw,lowerdir=/run/archiso/airootfs",
                                                 "/dev/loop0", json.dumps({"loopdevices": [loop]}), fs]
                ):
                    if accepted:
                        storage.check_live_image(rows, devices, {target})
                    else:
                        with self.assertRaises(RuntimeError):
                            storage.check_live_image(rows, devices, {target})

    def test_unknown_overlay(self):
        with patch.object(storage, "read", return_value="rw,lowerdir=/somewhere"):
            with self.assertRaises(RuntimeError):
                storage.check_live_image([], [], set())


class AdapterTests(unittest.TestCase):
    def test_version_guard(self):
        with patch.object(adapter, "version", return_value="4.6"):
            with self.assertRaises(RuntimeError):
                adapter.compatibility()

    def test_menu_and_install(self):
        class Menu:
            def __init__(self, *args, **kwargs):
                self.items = self._get_menu_options()

            def _get_menu_options(self):
                return [NS(key=k, action=True, read_only=False)
                        for k in ("disk_config", "kernels", "bootloader_config", "packages")]

        class Layout(NS):
            disk_encryption = None

            @staticmethod
            def parse_arg(args):
                return NS(device_modifications=[NS(get_root_partition=lambda: True)])

        cfg = NS(packages=[])
        handler = NS(config=cfg, args=NS(silent=False))
        guided = Mock(GlobalMenu=Menu, ArchConfigHandler=lambda: handler)
        guided.Bootloader.NO_BOOTLOADER = "none"
        boot = NS(get_default=lambda *args: NS(bootloader="none", uki=False))
        devices = Mock()
        with TemporaryDirectory() as tmp, patch.object(
            adapter, "compatibility", return_value=(guided, devices, Layout, NS(Pre_mount=NS(value="pre")), boot)
        ):
            mount = Path(tmp)
            for name in ("etc/fstab", "boot/vmlinuz-linux"):
                (mount / name).parent.mkdir()
                (mount / name).touch()
            guided.tui.run.side_effect = [None, cfg, False, cfg, True]
            self.assertIsNone(adapter.configure(mount, "intel-ucode"))
            self.assertIsNone(adapter.configure(mount, "intel-ucode"))
            install = adapter.configure(mount, "intel-ucode")
            menu = guided.tui.run.call_args_list[-2].args[0]
            self.assertEqual([i.read_only for i in menu.items], [True, True, True, False])
            guided.perform_installation.assert_not_called()
            install()
            devices.load_devices.assert_called_once()
            guided.perform_installation.assert_called_once()
            self.assertTrue(handler.args.silent)
            self.assertEqual(cfg.kernels, ["linux"])
            self.assertIn("intel-ucode", cfg.packages)


class ReleaseTests(unittest.TestCase):
    def test_bootstrap(self):
        with TemporaryDirectory() as directory:
            work = Path(directory)
            (work / "install.sh").write_bytes((ROOT / "install.sh").read_bytes())
            data = work / "build/installer"
            data.mkdir(parents=True)
            (data / "SOURCES").write_text("fixture")
            (data / "install.py").write_text("print('test payload')")
            subprocess.run(["bash", ROOT / "scripts/release.sh", "https://example.org/releases/v1"],
                           cwd=work, check=True)
            # Substitute local files for the network and a noninteractive test console.
            curl = work / "curl"
            curl.write_text('#!/bin/bash\nfile=${!#}\ncp "$FIXTURES/${file##*/}" .\n')
            curl.chmod(0o755)
            release = work / "release"
            script = (release / "install.sh").read_text().replace("/dev/tty", "/dev/null")
            env = dict(os.environ, FIXTURES=str(release), PATH=f"{work}:{os.environ['PATH']}")
            for change in (None, "installer.tar.gz", "SHA256SUMS.sig", "SHA256SUMS"):
                with self.subTest(change=change):
                    if change:
                        path = release / change
                        original = path.read_bytes()
                        path.write_bytes(b"bad")
                    result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=env)
                    self.assertEqual(result.returncode == 0, change is None, result.stderr)
                    self.assertEqual("test payload" in result.stdout, change is None)
                    if change:
                        path.write_bytes(original)
