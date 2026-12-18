"""In CI, instantiate the actual Archinstall menu and cancel at the UI boundary."""
from pathlib import Path
import sys
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "installer"))
import adapter
import boards

guided = adapter.compatibility()[0]
with patch.object(guided.tui, "run", return_value=None) as ui:
    assert adapter.configure(Path("/mnt"), "intel-ucode") is None
    menu = ui.call_args.args[0]
    for key in ("disk_config", "bootloader_config", "kernels"):
        item = menu._item_group.find_by_key(key)
        assert item.read_only and item.action is None, key
    assert menu._validate_bootloader() is None

cfg = boards.resolve(Path("build/installer/boards.ini"), {"dedede"})
assert cfg["limit"] == 512 << 20 and cfg["start"] == 1 << 20
