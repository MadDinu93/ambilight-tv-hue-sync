"""Build a copy of the integration that can be installed next to the released one.

It gets its own domain, name, panel and web component, so the two share no settings, pairings or entities.
Usage: python tools/make_test_build.py   ->   build/ambilight_hue_stream_test (and a .zip of it)
"""

import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOMAIN, NAME = "ambilight_hue_stream", "Ambilight TV + Hue Sync"
TEST_DOMAIN, TEST_NAME = f"{DOMAIN}_test", f"{NAME} TEST"
# text -> replacement, in every text file; each one has to be found at least once
REPLACE = {
    DOMAIN: TEST_DOMAIN,
    NAME: TEST_NAME,
    "ambilight-hue-panel": "ambilight-hue-test-panel",  # a web component name can be registered only once per page
    'PANEL_URL = "ambilight-hue"': 'PANEL_URL = "ambilight-hue-test"',
}


def main() -> None:
    build = ROOT / "build"
    out = build / TEST_DOMAIN
    if out.exists():
        shutil.rmtree(out)
    shutil.copytree(ROOT / "custom_components" / DOMAIN, out, ignore=shutil.ignore_patterns("__pycache__"))
    missing = set(REPLACE)
    for path in out.rglob("*"):
        if path.suffix not in (".py", ".js", ".json", ".yaml"):
            continue
        text = path.read_text("utf8")
        for old, new in REPLACE.items():
            if old in text:
                missing.discard(old)
                text = text.replace(old, new)
        path.write_text(text, "utf8", newline="\n")
    if missing:
        raise SystemExit(f"not found, the test build would clash with the released one: {missing}")
    archive = shutil.make_archive(str(out), "zip", build, TEST_DOMAIN)
    print(out, archive, sep="\n")


if __name__ == "__main__":
    main()
