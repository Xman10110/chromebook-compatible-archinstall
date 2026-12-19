"""Return structured boot checks without disk identifiers or account data."""
import os
from pathlib import Path
import subprocess
from common import VERSION, boot_target, device_id, inventory, read


def diagnose(cfg, state, validate, compare):
    report = {"version": VERSION, "board": cfg["board"], "limit_bytes": cfg["limit"]}
    checks = report["checks"] = {}
    try:
        disk, kernel = boot_target(inventory(), cfg, device_id(os.stat("/").st_dev))
    except (RuntimeError, OSError, subprocess.CalledProcessError):
        checks["GPT layout and root/kernel PARTUUIDs"] = False
        return report
    checks["GPT layout and root/kernel PARTUUIDs"] = True

    def test(label, callback):
        try:
            checks[label] = bool(callback())
        except (OSError, RuntimeError, subprocess.CalledProcessError):
            checks[label] = False

    test("Boot priority and success", lambda: all(
        read("cgpt", "show", "-i", "1", flag, disk["path"]) == expected
        for flag, expected in (("-P", "10"), ("-S", "1"), ("-T", "0"))))
    current = state/"current.vboot"
    previous = state/"previous.vboot"
    report["image_bytes"] = current.stat().st_size if current.is_file() else 0
    test("Current image size and signature", lambda: validate(current, cfg["limit"]) is None)
    if previous.exists():
        test("Previous image size and signature", lambda: validate(previous, cfg["limit"]) is None)
    report["previous_available"] = previous.is_file()

    def matches():
        with open(kernel["path"], "rb") as device:
            return compare(device, current)
    test("Partition readback", matches)
    hook = Path("/etc/initcpio/post/90-chromebook-boot")
    test("Update hook", lambda: os.access(hook, os.X_OK) and "chromebook-boot rebuild" in hook.read_text())
    test("Kernel and initramfs", lambda: all(Path("/boot", f).stat().st_size > 0
                                            for f in ("vmlinuz-linux","initramfs-linux.img")))
    return report
