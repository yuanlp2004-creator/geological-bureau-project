"""Build a signed, full Windows update from the audited internal build. Never uploads."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from urllib.parse import urlsplit

from build_release_manifest import APP_ROOT, REPO_ROOT, package_version, sha256


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True, help="Public directory containing the installer")
    parser.add_argument("--notes", required=True, help="Plain text release notes")
    args = parser.parse_args()
    version = package_version()
    base = urlsplit(args.base_url)
    if (base.scheme != "https" or not base.hostname or base.username is not None or base.password is not None
            or base.query or base.fragment or len(args.notes.encode()) > 12000):
        parser.error("Use an HTTPS directory URL and at most 12000 bytes of notes")
    if not (os.getenv("TAURI_SIGNING_PRIVATE_KEY") or os.getenv("TAURI_SIGNING_PRIVATE_KEY_PATH")):
        parser.error("Set the Tauri signing key in the release environment")
    manifest = json.loads((REPO_ROOT / "docs" / "releases" / version / "internal-test-manifest.json")
                          .read_text(encoding="utf-8"))
    if (manifest["version"] != version or manifest["webview2_install_mode"] != "offlineInstaller"
            or not manifest["installers"]):
        raise RuntimeError("Build the matching offline installer first")
    for name in ("desktop", "sidecar"):
        item = manifest["components"][name]
        if sha256(REPO_ROOT / item["path"]) != item["sha256"]:
            raise RuntimeError(f"Release manifest mismatch for {name}")
    output = APP_ROOT / ".local" / "releases" / f"update-{version}"
    if output.exists():
        raise FileExistsError(f"Keep one immutable update per version: {output}")
    # Use a separate target to keep the first-install bundle and its hash intact.
    cli = ["node", str(APP_ROOT / "node_modules" / "@tauri-apps" / "cli" / "tauri.js")]
    override = {"bundle": {"windows": {"webviewInstallMode": {"type": "skip", "silent": None}}}}
    with tempfile.TemporaryDirectory(prefix="geospectrum-update-") as tmp:
        release = Path(tmp) / "release"
        release.mkdir()
        shutil.copy2(REPO_ROOT / manifest["components"]["desktop"]["path"], release / "geospectrum.exe")
        subprocess.run([*cli, "bundle", "--ci", "--bundles", "nsis", "--config", json.dumps(override)],
                       cwd=APP_ROOT, env={**os.environ, "CARGO_TARGET_DIR": tmp}, check=True)
        package = release / "bundle" / "nsis" / f"GeoSpectrum_{version}_x64-setup.exe"
        subprocess.run([*cli, "signer", "sign", "--app-version", version, str(package)],
                       cwd=APP_ROOT, check=True, stdout=subprocess.DEVNULL)
        signature = package.with_suffix(".exe.sig").read_text(encoding="utf-8").strip()
        payload = {
            "version": version,
            "notes": args.notes,
            "platforms": {"windows-x86_64": {
                "url": f"{args.base_url.rstrip('/')}/{package.name}",
                "signature": signature,
            }},
        }
        output.mkdir(parents=True, exist_ok=False)
        shutil.copy2(package, output / package.name)
        (output / "latest.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"{output} ({package.stat().st_size} bytes, SHA-256 {sha256(package)})")


if __name__ == "__main__":
    main()
