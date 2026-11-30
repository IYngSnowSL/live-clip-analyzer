"""Sparse, offline screen text recognition for a reviewed time range."""
from __future__ import annotations

import asyncio
import hashlib
import json
import math
import os
import re
import shutil
import tempfile
from collections.abc import Callable
from pathlib import Path

from .ffmpeg_utils import ffmpeg_bin, run_async
from .identity import digest, source_identity

_OCR_SLOT = asyncio.Semaphore(1)
_SCRIPT = Path(__file__).with_name("winrt_ocr.ps1")
_VERSION = "winrt-sparse-v1"


class OCRUnavailable(RuntimeError):
    pass


def sample_times(start: float, end: float) -> list[float]:
    span = end - start
    count = min(7, max(3, math.ceil(span / 25) + 2))
    return list(dict.fromkeys(
        round(start + span * (index + 0.5) / count, 3) for index in range(count)))


async def inspect_screen_text(video: Path, start: float, end: float,
                              get_cached: Callable[[], dict]) -> dict:
    powershell = shutil.which("powershell.exe") if os.name == "nt" else None
    if not powershell:
        raise OCRUnavailable("画面文字识别需要 Windows OCR 和已安装的识别语言")
    source = await asyncio.to_thread(source_identity, video)
    key = digest([_VERSION, source, start, end])
    async with _OCR_SLOT:
        cached = get_cached()
        if cached.get("key") == key:
            return cached
        with tempfile.TemporaryDirectory(prefix="lca-ocr-") as staged:
            folder = Path(staged)
            times = {}
            seen_frames = set()
            for index, timestamp in enumerate(sample_times(start, end)):
                name = f"{index:03}.png"
                img = folder / name
                await run_async([
                    ffmpeg_bin(), "-nostdin", "-hide_banner", "-loglevel", "error",
                    "-ss", str(timestamp), "-i", str(video), "-map", "0:v:0",
                    "-frames:v", "1", "-vf", "scale=w='min(1440,iw)':h=-2",
                    "-threads", "1", str(img),
                ], timeout=60)
                if not img.is_file():
                    continue
                signature = hashlib.sha256(img.read_bytes()).digest()
                if signature in seen_frames:
                    img.unlink()
                    continue
                seen_frames.add(signature)
                times[name] = timestamp

            if not times:
                raise RuntimeError("候选区间没有可识别的画面")
            output, _ = await run_async([
                powershell, "-NoLogo", "-NoProfile", "-NonInteractive",
                "-ExecutionPolicy", "Bypass", "-File", str(_SCRIPT),
                "-FrameDirectory", str(folder),
            ], timeout=180)
            response = json.loads(output.decode("utf-8-sig"))
            if response.get("error"):
                raise OCRUnavailable(str(response["error"]))

    hits = []
    seen_text = set()
    for row in response["frames"]:
        text = re.sub(r"(?<=[\u3400-\u9fff])\s+(?=[\u3400-\u9fff])", "", str(row["text"]))
        text = " ".join(text.split())[:500]
        normalized = text.casefold()
        if text and normalized not in seen_text:
            hits.append({"t": times[row["name"]], "text": text})
            seen_text.add(normalized)
    return {"key": key, "start": start, "end": end, "frames": len(times),
            "language": response["language"], "hits": hits}
