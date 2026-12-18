"""Archinstall 4.5 integration. No disk operations or reboot menu delegated."""
import sys
from pathlib import Path
from importlib.metadata import version

from common import require


def compatibility():
    require(version("archinstall") in ("4.5", "4.5.0"),
            "Use an Archiso with Archinstall 4.5. Other versions need adapter tests.")
    from archinstall.scripts import guided
    from archinstall.lib.disk.device_handler import device_handler
    from archinstall.lib.models.device import DiskLayoutConfiguration, DiskLayoutType
    from archinstall.lib.models.bootloader import BootloaderConfiguration
    return guided, device_handler, DiskLayoutConfiguration, DiskLayoutType, BootloaderConfiguration


def configure(mount, ucode):
    guided, devices, Layout, LayoutType, Boot = compatibility()
    original = sys.argv
    try:
        sys.argv = ["archinstall", "--skip-boot"]
        handler = guided.ArchConfigHandler()
    finally:
        sys.argv = original
    cfg = handler.config
    mirrors = guided.MirrorListHandler(offline=False)
    locked = {
        "disk_config": Layout(config_type=LayoutType.Pre_mount, device_modifications=[], mountpoint=mount),
        "bootloader_config": Boot.get_default(False, True),
        "kernels": ["linux"],
    }
    for key, value in locked.items():
        setattr(cfg, key, value)

    class Menu(guided.GlobalMenu):
        def _get_menu_options(self):
            options = super()._get_menu_options()
            for item in options:
                if item.key in locked:
                    item.value = locked[item.key]
                    item.read_only = True
                    item.action = None
            return options

    menu = Menu(cfg, mirrors, skip_boot=True, title="Chromebook • Arch Linux • Depthcharge")
    if guided.tui.run(menu) is None:
        return None
    require(cfg.kernels == ["linux"] and cfg.bootloader_config and
            cfg.bootloader_config.bootloader == guided.Bootloader.NO_BOOTLOADER and
            not cfg.bootloader_config.uki and cfg.disk_config and
            cfg.disk_config.config_type == LayoutType.Pre_mount and
            not cfg.disk_config.disk_encryption, "Unsafe Archinstall settings")
    cfg.packages = list(dict.fromkeys([*filter(None, cfg.packages or []), "linux-firmware", "mkinitcpio", ucode]))
    if not guided.tui.run(lambda: guided.confirm_config(cfg)):
        return None

    def install():
        devices.load_devices()
        cfg.disk_config = Layout.parse_arg({"config_type": LayoutType.Pre_mount.value,
                                             "mountpoint": str(mount)})
        require(cfg.disk_config and len(cfg.disk_config.device_modifications) == 1 and
                cfg.disk_config.device_modifications[0].get_root_partition(),
                "Archinstall did not recognize the pre-mounted root")
        handler.args.silent = True
        handler.args.mountpoint = Path(mount)
        guided.perform_installation(handler, mirrors, guided.AuthenticationHandler(),
                                    guided.ApplicationHandler())
        require((mount / "etc/fstab").is_file() and (mount / "boot/vmlinuz-linux").is_file(),
                "Archinstall did not complete successfully")

    return install
