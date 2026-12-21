"""Publish the GitHub release for the current version tag: the Windows exe and
the Android APKs, all with the same version (from git tags, see
nyaatorrent/version.py).

Usage: `make release`, after:
    git tag vX.Y.Z            (on the commit to release)
    make build                (dist/NyaaTorrent_VX.Y.Z.exe)
    cd nyaaandroidtorrent && gradlew assembleRelease

The exe is uploaded as NyaaTorrent.exe, so
https://github.com/<repo>/releases/latest/download/NyaaTorrent.exe is always the
newest one. Release notes are GitHub's generated list of changes since the
previous tag. APKs must be signed with the release key (never the debug key).
Signs in with the GitHub login Git already has (Git Credential
Manager), or GITHUB_TOKEN when set; never prints it.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from nyaatorrent.version import from_git  # noqa: E402

DIST = ROOT / "dist"
APK_DIR = ROOT / "nyaaandroidtorrent/app/build/outputs/apk/release"
API = "https://api.github.com"


def git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout.strip()


def repo_slug() -> str:
    url = git("remote", "get-url", "origin")
    m = re.search(r"github\.com[:/](.+?)(?:\.git)?$", url)
    if not m:
        sys.exit(f"origin is not a GitHub repo: {url}")
    return m.group(1)


def token() -> str:
    if os.environ.get("GITHUB_TOKEN"):
        return os.environ["GITHUB_TOKEN"]
    out = subprocess.run(
        ["git", "credential", "fill"],
        input="protocol=https\nhost=github.com\n\n",
        capture_output=True,
        text=True,
    ).stdout
    for line in out.splitlines():
        if line.startswith("password="):
            return line.split("=", 1)[1]
    sys.exit("No GitHub login found: sign in with Git, or set GITHUB_TOKEN.")


def apk_version() -> str | None:
    """versionName the APKs in APK_DIR were built with."""
    meta = APK_DIR / "output-metadata.json"
    if not meta.is_file():
        return None
    elements = json.loads(meta.read_text(encoding="utf-8")).get("elements", [])
    names = {e.get("versionName") for e in elements}
    return names.pop() if len(names) == 1 else None


def apksigner() -> Path | None:
    sdk = os.environ.get("ANDROID_HOME") or os.environ.get("ANDROID_SDK_ROOT")
    local = ROOT / "nyaaandroidtorrent/local.properties"
    if not sdk and local.is_file():
        for line in local.read_text(encoding="utf-8").splitlines():
            if line.startswith("sdk.dir="):
                sdk = line.split("=", 1)[1].replace("\\:", ":").replace("\\\\", "\\")
    tools = sorted(Path(sdk).glob("build-tools/*/apksigner.bat")) if sdk else []
    return tools[-1] if tools else None


def check_signed(apks: list[Path]) -> None:
    """Every APK must carry the release key: never the debug key, never none."""
    tool = apksigner()
    if tool is None:
        sys.exit("apksigner not found (Android SDK build-tools): can't check keys.")
    for apk in apks:
        out = subprocess.run(
            [str(tool), "verify", "--print-certs", str(apk)],
            capture_output=True,
            text=True,
        )
        if out.returncode != 0 or "CN=Android Debug" in out.stdout:
            sys.exit(
                f"{apk.name} isn't signed with the release key: set it up in "
                "~/.gradle/gradle.properties (see nyaaandroidtorrent/README.md)."
            )


def assets(version: str) -> list[tuple[Path, str]]:
    exe = DIST / f"NyaaTorrent_V{version}.exe"
    if not exe.is_file():
        sys.exit(f"{exe.name} not found in dist/: run `make build` first.")
    built = apk_version()
    if built != version:
        sys.exit(
            f"The APKs are version {built or 'unknown'}, not {version}: run "
            "`gradlew assembleRelease` in nyaaandroidtorrent/ first."
        )
    apks = sorted(APK_DIR.glob("NyaaTorrent-*-release.apk"))
    if not apks:
        sys.exit("No signed APKs found: run `gradlew assembleRelease` first.")
    check_signed(apks)
    return [(exe, "NyaaTorrent.exe")] + [(p, p.name) for p in apks]


class GitHub:
    def __init__(self, slug: str, key: str) -> None:
        self.slug = slug
        self.headers = {
            "Authorization": f"Bearer {key}",
            "Accept": "application/vnd.github+json",
            "User-Agent": "nyaatorrent-release",
        }

    def call(
        self,
        url: str,
        data: bytes | None = None,
        method: str = "GET",
        content_type: str = "application/json",
    ) -> dict:
        headers = dict(self.headers)
        if data is not None:
            headers["Content-Type"] = content_type
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=3600) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            sys.exit(f"{method} {url} failed: {e.code} {e.read()[:300]!r}")

    def release_exists(self, tag: str) -> bool:
        req = urllib.request.Request(
            f"{API}/repos/{self.slug}/releases/tags/{tag}", headers=self.headers
        )
        try:
            urllib.request.urlopen(req, timeout=60).close()
            return True
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return False
            raise


def main() -> None:
    version = from_git()
    if version is None or "-dev" in version:
        sys.exit(
            f"This commit is version {version or 'unknown'}, not a release: "
            "tag it first (git tag vX.Y.Z), then build both apps again."
        )
    if git("status", "--porcelain", "--untracked-files=no"):
        sys.exit("There are uncommitted changes: commit them, tag, and rebuild.")
    tag = f"v{version}"
    files = assets(version)
    gh = GitHub(repo_slug(), token())
    if gh.release_exists(tag):
        sys.exit(f"Release {tag} already exists on GitHub.")

    print(f"Pushing tag {tag}...", flush=True)
    subprocess.run(["git", "push", "origin", tag], cwd=ROOT, check=True)

    rel = gh.call(
        f"{API}/repos/{gh.slug}/releases",
        json.dumps(
            {"tag_name": tag, "name": tag, "generate_release_notes": True}
        ).encode(),
        "POST",
    )
    print(f"Release created: {rel['html_url']}", flush=True)
    upload = rel["upload_url"].split("{")[0]
    for path, name in files:
        print(f"Uploading {name} ({path.stat().st_size / 1e6:.0f} MB)...", flush=True)
        gh.call(
            f"{upload}?name={name}",
            path.read_bytes(),
            "POST",
            "application/octet-stream",
        )
    print("Done.")


if __name__ == "__main__":
    main()
