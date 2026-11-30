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
MANIFEST_VERSION = 2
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


def plan_chunks(duration: float, chunk_seconds: int, audio_format: str = "mp3") -> list[dict]:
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
            "name": f"chunk_{i:04d}.{audio_format}",
            "src_start": round(start, 3),
            "src_end": round(end, 3),
            "planned_seconds": round(end - start, 3),
        })
    return chunks


async def extract_audio_chunks(src: str | Path, out_dir: str | Path,
                               chunk_seconds: int = 1800,
                               concurrency: int = 2,
                               manifest_path: str | Path | None = None, *,
                               info: dict | None = None, source: dict | None = None,
                               audio_format: str = "mp3") -> dict:
    """一次顺序读取源文件，直接生成 16 kHz 单声道分块与源坐标清单。"""
    if audio_format not in ("mp3", "wav"):
        raise ValueError(f"不支持的音频块格式: {audio_format}")
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    target_manifest = Path(manifest_path) if manifest_path else out_dir / MANIFEST_NAME
    source = source if source is not None else await asyncio.to_thread(source_identity, src)
    info = info if info is not None else await ffprobe_info(src)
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
    chunks = plan_chunks(duration, chunk_seconds, audio_format)
    if not chunks:
        raise RuntimeError("源音轨太短，无法进行语音转写")
    manifest = {
        "version": MANIFEST_VERSION,
        "source": str(src),
        "source_identity": source,
        "duration": round(duration, 3),
        "chunk_seconds": chunk_seconds,
        "audio_format": audio_format,
        "chunks": chunks,
    }
    previous = load_manifest(target_manifest)
    names = {chunk["name"] for chunk in chunks}
    if previous == manifest and all((out_dir / name).is_file() and
                                    (out_dir / name).stat().st_size > 0 for name in names):
        return manifest

    # 时间戳空档补静音。PCM 帧每 100 ms 一个包，整秒分块不受编码器延迟影响。
    sample_count = round(duration * 16000)
    filters = f"aresample=16000:async=1:first_pts=0,apad=whole_len={sample_count},atrim=end_sample={sample_count}"
    codec = ["-c:a", "libmp3lame", "-q:a", "4"]
    if audio_format == "wav":
        filters += ",asetnsamples=n=1600:p=0"
        codec = ["-c:a", "pcm_s16le"]
    with tempfile.TemporaryDirectory(prefix=".audio-", dir=out_dir) as staged:
        staging = Path(staged)
        await run_async([
            ffmpeg_bin(), "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
            "-i", str(src), "-map", "0:a:0", "-ac", "1", "-af", filters, *codec,
            "-f", "segment", "-segment_time", str(chunk_seconds), "-segment_start_number", "0",
            "-reset_timestamps", "1", str(staging / f"chunk_%04d.{audio_format}"),
        ], timeout=7200)
        if any(not (staging / name).is_file() or (staging / name).stat().st_size == 0 for name in names):
            raise RuntimeError("FFmpeg 未生成完整音频分块，保留旧清单供诊断")
        target_manifest.unlink(missing_ok=True)
        for name in names:
            os.replace(staging / name, out_dir / name)
    for pattern in ("chunk_*.mp3", "chunk_*.wav", "full.mp3"):
        for stale in out_dir.glob(pattern):
            if stale.name not in names:
                stale.unlink(missing_ok=True)
    _atomic_write_json(target_manifest, manifest)
    return manifest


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


async def convert_to_mp4(src: str | Path, dst: str | Path, *, info: dict | None = None) -> dict:
    """转成浏览器可播放的 MP4。

    R20：MP4 容器不等于浏览器可播放。先按 codec 判定：
    - 编码可播且可无损封装 → 尽量 -c copy（快）；
    - 编码不可播（如 HEVC）→ 直接转 H.264/AAC，避免“装进 mp4 但播不了”。
    返回 {"path", "mode": copy|transcode|reuse, "reason", "playable_in": [...]}
    """
    dst = Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    info = info if info is not None else await ffprobe_info(src)
    v = str(info.get("video_codec") or "").lower()
    a = str(info.get("audio_codec") or "").lower()

    playable = v in BROWSER_VIDEO_CODECS and (not a or a in BROWSER_AUDIO_CODECS)
    muxable = v in MP4_MUX_VIDEO_CODECS and (not a or a in MP4_MUX_AUDIO_CODECS)

    if (dst.exists() and dst.stat().st_size > 0
            and dst.stat().st_mtime_ns >= Path(src).stat().st_mtime_ns):
        return {"path": str(dst), "mode": "reuse", "playable": playable,
                "reason": "已存在预览文件"}

    with tempfile.TemporaryDirectory(prefix=".preview-", dir=dst.parent) as staged:
        output = Path(staged) / dst.name
        mode, reason = await _encode_preview(src, output, playable, muxable, v, a)
        os.replace(output, dst)
    return {"path": str(dst), "mode": mode, "playable": True, "reason": reason}


async def _encode_preview(src: str | Path, dst: Path, playable: bool, muxable: bool,
                          video_codec: str, audio_codec: str) -> tuple[str, str]:
    if playable and muxable:
        cmd = [ffmpeg_bin(), "-y", "-i", str(src),
               "-c", "copy", "-movflags", "+faststart", str(dst)]
        try:
            await run_async(cmd, timeout=7200)
            return "copy", f"编码 {video_codec}/{audio_codec or '-'} 可无损封装"
        except RuntimeError as exc:
            print(f"[ffmpeg] 无损转封装失败，转码预览: {exc}")

    cmd = [
        ffmpeg_bin(), "-y", "-i", str(src),
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
        "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", str(dst),
    ]
    await run_async(cmd, timeout=7200)
    reason = (f"编码 {video_codec}/{audio_codec or '-'} 浏览器不可播放，已转 H.264/AAC"
              if not playable else "无损转封装不可用，已转 H.264/AAC")
    return "transcode", reason


def format_ts(seconds: float) -> str:
    """秒数格式化为 HH:MM:SS。"""
    seconds = max(0, int(seconds))
    h = seconds // 3600
    m = (seconds % 3600) // 60
    s = seconds % 60
    return f"{h:02d}:{m:02d}:{s:02d}"
