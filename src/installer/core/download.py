"""installer.core.download — 진행률 표시 다운로드."""
from __future__ import annotations

import sys
import urllib.request
from pathlib import Path

from .console import info, ok

#: Longest silence tolerated on the connection, not a limit on the whole file.
STALL_TIMEOUT = 60
_CHUNK = 256 * 1024


def download_with_progress(url: str, dest: Path, label: str = ""):
    """진행률 표시 다운로드 (stdlib only).

    Raises:
        RuntimeError: 다운로드 실패
    """
    info(f"다운로드: {label or dest.name}")
    info(f"  → {dest}")

    stream = sys.stdout
    try:
        interactive = bool(stream is not None and stream.isatty())
    except (AttributeError, OSError, ValueError):
        interactive = False
    last_bucket = {"value": -1}

    def report(received, totalsize):
        if stream is None or totalsize <= 0:
            return
        d = min(received, totalsize)
        pct = min(100, d * 100 / totalsize)
        mb_n = d / (1024 ** 2)
        mb_t = totalsize / (1024 ** 2)
        filled = int(30 * pct / 100)
        bar = "█" * filled + "░" * (30 - filled)
        if interactive:
            stream.write(
                f"\r  [{bar}] {pct:5.1f}%  {mb_n:7.1f}/{mb_t:7.1f} MB"
            )
        else:
            # A GUI installer reads this pipe line-by-line. Throttle to one
            # update per percent instead of turning every received block
            # into a queued UI event.
            bucket = int(pct)
            if bucket == last_bucket["value"] and pct < 100:
                return
            last_bucket["value"] = bucket
            stream.write(
                f"  [{bar}] {pct:5.1f}%  {mb_n:7.1f}/{mb_t:7.1f} MB\n"
            )
        stream.flush()

    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        with urllib.request.urlopen(url, timeout=STALL_TIMEOUT) as response:
            total = int(response.headers.get("Content-Length") or 0)
            received = 0
            with open(dest, "wb") as output:
                while block := response.read(_CHUNK):
                    output.write(block)
                    received += len(block)
                    report(received, total)
        # A dropped connection ends the body early without raising.
        if total and received != total:
            raise OSError(f"연결이 끊겨 {received}/{total}바이트만 받았습니다")
        if stream is not None:
            stream.write("\n")
        ok(f"완료 ({dest.stat().st_size / (1024 ** 2):.1f} MB)")
    except Exception as e:
        if stream is not None:
            stream.write("\n")
        if dest.exists():
            dest.unlink()
        raise RuntimeError(f"다운로드 실패: {e}")
