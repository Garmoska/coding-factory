"""Runtime build identity shown by MCP, health, and startup logs."""

from __future__ import annotations

import hashlib
import subprocess
from functools import lru_cache
from pathlib import Path

from . import __version__

_REPOSITORY_ROOT = Path(__file__).resolve().parents[3]


def _git_output(arguments: list[str]) -> str | None:
    try:
        completed = subprocess.run(
            ["git", *arguments],
            cwd=_REPOSITORY_ROOT,
            capture_output=True,
            timeout=2,
            check=False,
        )
    except Exception:  # noqa: BLE001 - build identity must never break startup
        return None
    if completed.returncode != 0:
        return None
    raw = completed.stdout
    if isinstance(raw, bytes):
        return raw.decode("utf-8", errors="replace").strip()
    return str(raw).strip()


def _worktree_fingerprint() -> str | None:
    diff = _git_output(["diff", "HEAD"])
    untracked = _git_output(["ls-files", "--others", "--exclude-standard"])
    if diff is None or untracked is None:
        return None
    digest = hashlib.sha256()
    digest.update(diff.encode("utf-8"))
    for name in sorted(line for line in untracked.splitlines() if line.strip()):
        path = _REPOSITORY_ROOT / name
        try:
            if not path.is_file() or path.stat().st_size > 2_000_000:
                continue
            digest.update(name.encode("utf-8"))
            digest.update(path.read_bytes())
        except OSError:
            continue
    return digest.hexdigest()[:6]


@lru_cache(maxsize=1)
def build_version() -> str:
    """Return a version that changes when the running code changes.

    Format: ``<package-version>+<short-sha>`` plus ``.dirty.<fingerprint>``
    when the working tree has uncommitted changes, so even uncommitted edits
    yield a distinguishable build id. Falls back to the package version when
    Git metadata is unavailable (for example in a source archive or container).
    """
    try:
        revision = _git_output(["rev-parse", "--short=7", "HEAD"])
        if not revision:
            return __version__
        status = _git_output(["status", "--porcelain"])
        if status is None or not status:
            return f"{__version__}+{revision}"
        fingerprint = _worktree_fingerprint()
        suffix = f".dirty.{fingerprint}" if fingerprint else ".dirty"
        return f"{__version__}+{revision}{suffix}"
    except Exception:  # noqa: BLE001 - build identity must never break startup
        return __version__
