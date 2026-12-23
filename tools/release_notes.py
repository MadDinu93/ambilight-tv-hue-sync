"""Print the CHANGELOG section of the version in the manifest, as the text of its GitHub release."""

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def release_notes(changelog: str, version: str) -> str:
    found = re.search(rf"^## {re.escape(version)}\n(.*?)(?=^## |\Z)", changelog, re.S | re.M)
    if not found or not found[1].strip():
        raise SystemExit(f"CHANGELOG.md has no text for {version}")
    return found[1].strip()


if __name__ == "__main__":
    manifest = json.loads((ROOT / "custom_components/ambilight_hue_stream/manifest.json").read_text("utf-8"))
    sys.stdout.reconfigure(encoding="utf-8")
    print(release_notes((ROOT / "CHANGELOG.md").read_text("utf-8"), manifest["version"]))
