"""FFmpeg / ffprobe 封装。

时间坐标约定（R07）：音频分块的偏移**只用源媒体坐标**（块 i 的起点 = i * chunk_seconds），
不累加编码后 mp3 的实际容器时长。编码会把块拉长几十毫秒，累加会在长录像上漂移。

块的清单写进 audio_manifest.json，供 ASR 与重打轴复用。
"""
from __future__ import annotations

import asyncio
import json
import math
import os
import shutil
import tempfile
from pathlib import Path
from typing import Any

from .identity import source_identity

MANIFEST_NAME = "audio_manifest.json"
MANIFEST_VERSION = 1
TAIL_EPSILON = 0.05  # 尾块小于这个值视为浮点误差，不再生成

# 浏览器（Chrome/Edge）可播放的编码
BROWSER_VIDEO_CODECS = {"h264", "vp8", "vp9", "av1"}
BROWSER_AUDIO_CODECS = {"aac", "mp3", "opus", "vorbis", "flac"}
# MP4 容器可无损封装的编码
MP4_MUX_VIDEO_CODECS = {"h264", "hevc", "av1", "mpeg4", "vp9"}
MP4_MUX_AUDIO_CODECS = {"aac", "mp3", "opus", "flac", "ac3", "eac3"}


def ffmpeg_bin() -> str:
    path = shutil.which("ffmpeg")
    if not path:
        raise FileNotFoundError("未找到 ffmpeg，请先安装并加入 PATH")
    return path


def ffprobe_bin() -> str:
    path = shutil.which("ffprobe")
    if not path:
        raise FileNotFoundError("未找到 ffprobe，请先安装并加入 PATH")
    return path


async def run_async(cmd: list[str], timeout: float = 7200) -> tuple[bytes, bytes]:
    """执行命令，返回 (stdout, stderr)。"""
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.communicate()
        raise TimeoutError(f"命令超时（>{timeout}s）: {' '.join(cmd[:6])}")
    except asyncio.CancelledError:
        proc.kill()
        try:
            await proc.wait()
        except Exception:  # noqa: BLE001
            pass
        raise
    if proc.returncode != 0:
        tail = stderr.decode("utf-8", errors="ignore")[-800:]
        raise RuntimeError(f"FFmpeg 执行失败: {' '.join(cmd[:6])}...\n{tail}")
    return stdout, stderr


async def ffprobe_info(video_path: str | Path) -> dict[str, Any]:
    """读取视频信息：时长、分辨率、帧率、编码。"""
    cmd = [
        ffprobe_bin(), "-v", "quiet", "-print_format", "json",
        "-show_format", "-show_streams", str(video_path),
    ]
    stdout, _ = await run_async(cmd, timeout=300)
    data = json.loads(stdout.decode("utf-8", errors="ignore"))
    fmt = data.get("format", {})
    try:
        duration = float(fmt.get("duration") or 0)
    except (TypeError, ValueError):
        duration = 0.0
    try:
        size = int(fmt.get("size") or 0)
    except (TypeError, ValueError):
        size = 0
    video_stream: dict[str, Any] = {}
    audio_stream: dict[str, Any] = {}
    for stream in data.get("streams", []):
        codec_type = stream.get("codec_type")
        if codec_type == "video" and not video_stream:
            video_stream = stream
        elif codec_type == "audio" and not audio_stream:
            audio_stream = stream

    if duration <= 0:
        for stream in data.get("streams", []):
            try:
                stream_duration = float(stream.get("duration") or 0)
                duration = max(duration, stream_duration)
            except (TypeError, ValueError):
                continue

    width = int(video_stream.get("width") or 0)
    height = int(video_stream.get("height") or 0)
    fps_text = video_stream.get("r_frame_rate") or video_stream.get("avg_frame_rate") or "0/1"
    try:
        parts = fps_text.split("/")
        if len(parts) == 2 and float(parts[1]) != 0:
            fps = float(parts[0]) / float(parts[1])
        elif len(parts) == 1:
            fps = float(parts[0])
        else:
            fps = 0.0
    except Exception:  # noqa: BLE001
        fps = 0.0
    return {
        "duration": duration,
        "size": size,
        "width": width,
        "height": height,
        "fps": fps,
        "video_codec": str(video_stream.get("codec_name") or "").lower(),
        "audio_codec": str(audio_stream.get("codec_name") or "").lower(),
    }


async def ffprobe_duration(path: str | Path) -> float:
    info = await ffprobe_info(path)
    return info.get("duration") or 0.0


def _atomic_write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".manifest-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def plan_chunks(duration: float, chunk_seconds: int) -> list[dict]:
    """按源媒体坐标规划音频块：向上取整，保留不足整块的尾段。"""
    chunk_seconds = max(1, int(chunk_seconds))
    if duration <= 0:
        return []
    count = int(math.ceil(duration / chunk_seconds))
    # 去掉浮点误差造成的空尾块
    while count > 1 and (count - 1) * chunk_seconds >= duration - TAIL_EPSILON:
        count -= 1
    chunks = []
    for i in range(count):
        start = i * chunk_seconds
        end = min(float(duration), start + chunk_seconds)
        if end - start <= TAIL_EPSILON:
            break
        chunks.append({
            "index": i,
            "name": f"chunk_{i:04d}.mp3",
            "src_start": round(start, 3),
            "src_end": round(end, 3),
            "planned_seconds": round(end - start, 3),
        })
    return chunks


async def extract_audio_chunks(src: str | Path, out_dir: str | Path,
                               chunk_seconds: int = 1800,
                               concurrency: int = 2,
                               manifest_path: str | Path | None = None) -> dict:
    """提取整段音频后按 -c copy 切块，返回块清单（源媒体坐标）。

    说明：FLV 本身没有索引，直接按 -ss 逐块切长视频会反复从头读取，
    因此先一次性抽出整段 mp3，再无损切分。
    """
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    target_manifest = Path(manifest_path) if manifest_path else out_dir / MANIFEST_NAME
    # V05：素材换了（大小/mtime/首尾指纹变了）就必须作废旧的分块与整段音频
    source = source_identity(src)
    previous = load_manifest(target_manifest)
    if previous and _manifest_source(previous) != source:
        removed = 0
        for stale in list(out_dir.glob("chunk_*.mp3")) + [out_dir / "full.mp3"]:
            try:
                if stale.exists():
                    stale.unlink()
                    removed += 1
            except OSError:
                pass
        print(f"[ffmpeg] 源素材身份变化，已作废 {removed} 个旧音频文件")
    info = await ffprobe_info(src)
    duration = float(info.get("duration") or 0)
    if duration <= 0:
        raise RuntimeError(f"无法读取音频时长: {src}")
    if not info.get("audio_codec"):
        return {"version": MANIFEST_VERSION, "source": str(src), "duration": 0.0,
                "chunk_seconds": int(chunk_seconds), "chunks": [],
                "reason": "no_audio_track"}

    chunk_seconds = int(chunk_seconds)
    if chunk_seconds <= 0:
        chunk_seconds = 1800

    full_audio = out_dir / "full.mp3"
    if not full_audio.exists():
        cmd = [
            ffmpeg_bin(), "-y", "-i", str(src),
            "-vn", "-ac", "1", "-ar", "16000",
            "-c:a", "libmp3lame", "-q:a", "4",
            str(full_audio),
        ]
        await run_async(cmd, timeout=7200)

    chunks = plan_chunks(duration, chunk_seconds)
    sem = asyncio.Semaphore(max(1, int(concurrency)))

    async def one(chunk: dict) -> None:
        out_path = out_dir / chunk["name"]
        if out_path.exists() and out_path.stat().st_size > 0:
            return
        take = max(TAIL_EPSILON, chunk["src_end"] - chunk["src_start"])
        cmd = [
            ffmpeg_bin(), "-y",
            "-ss", f"{chunk['src_start']:.3f}", "-i", str(full_audio),
            "-t", f"{take:.3f}",
            "-c", "copy",
            str(out_path),
        ]
        async with sem:
            await run_async(cmd, timeout=3600)

    if chunks:
        await asyncio.gather(*(one(c) for c in chunks))
    try:
        full_audio.unlink()
    except OSError:
        pass

    manifest = {
        "version": MANIFEST_VERSION,
        "source": str(src),
        "source_identity": source,
        "duration": round(duration, 3),
        "chunk_seconds": chunk_seconds,
        "chunks": chunks,
    }
    _atomic_write_json(target_manifest, manifest)
    return manifest


def _manifest_source(manifest: dict) -> dict:
    """兼容旧清单：没有 source_identity 时按路径/大小视为未知。"""
    ident = manifest.get("source_identity")
    if isinstance(ident, dict):
        return ident
    return {"status": "unknown", "path": str(manifest.get("source") or "")}


def load_manifest(path: str | Path) -> dict | None:
    p = Path(path)
    if not p.exists():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("version") != MANIFEST_VERSION:
        return None
    return data


async def convert_to_mp4(src: str | Path, dst: str | Path) -> dict:
    """转成浏览器可播放的 MP4。

    R20：MP4 容器不等于浏览器可播放。先按 codec 判定：
    - 编码可播且可无损封装 → 尽量 -c copy（快）；
    - 编码不可播（如 HEVC）→ 直接转 H.264/AAC，避免“装进 mp4 但播不了”。
    返回 {"path", "mode": copy|transcode|reuse, "reason", "playable_in": [...]}
    """
    dst = Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    info = await ffprobe_info(src)
    v = str(info.get("video_codec") or "").lower()
    a = str(info.get("audio_codec") or "").lower()

    playable = v in BROWSER_VIDEO_CODECS and (not a or a in BROWSER_AUDIO_CODECS)
    muxable = v in MP4_MUX_VIDEO_CODECS and (not a or a in MP4_MUX_AUDIO_CODECS)

    if dst.exists() and dst.stat().st_size > 0:
        return {"path": str(dst), "mode": "reuse", "playable": playable,
                "reason": "已存在预览文件"}

    if playable and muxable:
        cmd = [ffmpeg_bin(), "-y", "-i", str(src),
               "-c", "copy", "-movflags", "+faststart", str(dst)]
        try:
            await run_async(cmd, timeout=7200)
            return {"path": str(dst), "mode": "copy", "playable": True,
                    "reason": f"编码 {v}/{a or '-'} 可被浏览器播放且可无损封装"}
        except RuntimeError as exc:
            print(f"[ffmpeg] 无损转封装失败，转码预览: {exc}")

    cmd = [
        ffmpeg_bin(), "-y", "-i", str(src),
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
        "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", str(dst),
    ]
    await run_async(cmd, timeout=7200)
    reason = (f"编码 {v}/{a or '-'} 浏览器不可播放，已转 H.264/AAC"
              if not playable else f"编码 {v}/{a or '-'} 无法无损封装进 MP4，已转码")
    return {"path": str(dst), "mode": "transcode", "playable": True, "reason": reason}


def format_ts(seconds: float) -> str:
    """秒数格式化为 HH:MM:SS。"""
    seconds = max(0, int(seconds))
    h = seconds // 3600
    m = (seconds % 3600) // 60
    s = seconds % 60
    return f"{h:02d}:{m:02d}:{s:02d}"
