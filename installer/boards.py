"""Resolve inherited x86 boot parameters from the upstream board database."""
import configparser
from pathlib import Path
import re
from common import require


def resolve(database, names, hwid=""):
    ini = configparser.ConfigParser(interpolation=None, strict=False)
    with database.open() as stream:
        ini.read_file(stream)
    found = []
    for section in ini.sections():
        if not section.startswith("boards/amd64/"):
            continue
        entry = ini[section]
        code = entry.get("codename", "").lower()
        pattern = entry.get("hwid-match")
        if (hwid and pattern and re.match(pattern, hwid)) or (code and code in names):
            found.append(section)
    require(found, f"No x86 Depthcharge board definition for {sorted(names)}")
    section = max(found, key=len)
    require(all(section == s or section.startswith(s + "/") for s in found),
            "Conflicting board identities")
    settings = {}
    parts = section.split("/")
    for i in range(2, len(parts) + 1):
        name = "/".join(parts[:i])
        if name in ini:
            settings.update(ini[name])
    limit = re.fullmatch(r"(\d+)\s*MiB", settings.get("image-max-size", ""))
    require(limit and settings.get("image-format") == "zimage" and
            settings.get("arch") == "amd64", f"Unsupported boot parameters for {section}")
    return dict(board=section, start=int(settings["image-start-address"], 0),
                limit=int(limit[1]) << 20)


def detect(database):
    def field(name):
        path = Path("/sys/class/dmi/id", name)
        return path.read_text().strip() if path.exists() else ""
    hwid = field("product_sku")
    names = {field("board_name").lower(), field("product_name").lower()}
    bios = field("bios_version")
    if bios.startswith("Google_"):
        names.add(bios.split("_", 1)[1].split(".")[0].lower())
    names.discard("")
    require(field("sys_vendor").lower() == "google" or bios.startswith("Google_"),
            "Expected Chromebook firmware identifiers")
    return resolve(database, names, hwid)
