"""Generate the Jellyfin repository index for a versioned release."""
from datetime import datetime, timezone
from hashlib import md5
import json
import os
from pathlib import Path
import xml.etree.ElementTree as ET

import yaml

meta = yaml.safe_load(Path("build.yaml").read_text())
project = ET.parse("Jellyfin.Plugin.MusicAnalysis.csproj")
version = project.findtext("PropertyGroup/Version")
abi = project.findtext("PropertyGroup/JellyfinVersion")
if meta["version"] != version + ".0" or meta["targetAbi"] != abi + ".0":
    raise SystemExit("Align build.yaml version and targetAbi with the project")
tag = f"v{version}"
if os.getenv("GITHUB_REF_TYPE") == "tag" and os.environ["GITHUB_REF_NAME"] != tag:
    raise SystemExit(f"Expected tag {tag}")

repo = os.environ["GITHUB_REPOSITORY"]
plugin = {k: meta[k] for k in ("guid", "name", "description", "overview", "owner", "category")}
plugin["imageUrl"] = f"https://raw.githubusercontent.com/{repo}/{tag}/docs/img/cover.png"
previous = Path("previous/manifest.json")
versions = []
if previous.exists():
    [old] = json.loads(previous.read_text())
    if old["guid"] != plugin["guid"]:
        raise SystemExit("Plugin identity changed")
    versions = old["versions"]
    if any(tuple(map(int, v["version"].split("."))) >= tuple(map(int, meta["version"].split(".")))
           for v in versions):
        raise SystemExit("Release version must increase")

archive = Path("dist/MusicAnalysis.zip")
plugin["versions"] = [{
    "version": meta["version"],
    "targetAbi": meta["targetAbi"],
    "sourceUrl": f"https://github.com/{repo}/releases/download/{tag}/{archive.name}",
    "checksum": md5(archive.read_bytes(), usedforsecurity=False).hexdigest(),
    "timestamp": datetime.now(timezone.utc).isoformat(),
    "changelog": meta.get("changelog", ""),
}, *versions]
Path("dist/manifest.json").write_text(json.dumps([plugin], indent=2) + "\n")
