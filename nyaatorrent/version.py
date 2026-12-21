"""The app's version, taken from git tags (vX.Y.Z), the same for the Windows
exe and the Android APKs (nyaaandroidtorrent/app/build.gradle.kts reads the
tags the same way).

- At a tag: "2.1.0".
- N commits after it: "2.1.0-dev.N" (a test build of what comes next).
- No tag or no git: "0.0.0".

The exe can't run git, so scripts/build_exe.py writes the version into
nyaatorrent/_build_version.py (not in git), which wins when it exists.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_DESCRIBE = re.compile(r"^v(\d+)\.(\d+)\.(\d+)-(\d+)-g[0-9a-f]+$")


def parse_describe(described: str) -> str | None:
    """`git describe --long` output (v2.1.0-5-gabc1234) → "2.1.0-dev.5"."""
    m = _DESCRIBE.match(described.strip())
    if not m:
        return None
    major, minor, patch, ahead = m.groups()
    base = f"{int(major)}.{int(minor)}.{int(patch)}"
    return base if ahead == "0" else f"{base}-dev.{int(ahead)}"


def version_code(version: str) -> int:
    """Android versionCode: grows with every release and every dev build
    after it. 2.1.0 → 2010000, 2.1.0-dev.5 → 2010005, 2.1.1 → 2010100."""
    m = re.match(r"^(\d+)\.(\d+)\.(\d+)(?:-dev\.(\d+))?$", version)
    if not m:
        return 1
    major, minor, patch, ahead = (int(g or 0) for g in m.groups())
    return major * 1_000_000 + minor * 10_000 + patch * 100 + min(ahead, 99)


def from_git(root: Path = ROOT) -> str | None:
    if not (root / ".git").exists():
        return None
    try:
        out = subprocess.run(
            ["git", "describe", "--tags", "--long", "--match", "v[0-9]*"],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return parse_describe(out.stdout) if out.returncode == 0 else None


def current() -> str:
    try:
        from nyaatorrent._build_version import VERSION  # written by build_exe

        return VERSION
    except ImportError:
        return from_git() or "0.0.0"
