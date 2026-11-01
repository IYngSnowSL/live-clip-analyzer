"""ASR 语音转写：自动分块，合并时间戳；SRT 字幕附属文件。

偏移（R07）：块的时间偏移一律取 audio_manifest.json 里的**源媒体坐标** src_start，
不再用 coding 之后的容器时长累加。失败块记录到覆盖率里（R05），不再静默跳过。
"""
from __future__ import annotations

import re
from pathlib import Path

from .ai_client import AIError
from .coverage import build_asr_coverage


async def transcribe_chunks(client, chunks_dir: str | Path, manifest: dict,
                            language: str = "") -> tuple[list[dict], dict]:
    """转写音频块目录，返回 ([{start, end, text}], 覆盖率)。

    时间为相对原视频（源媒体）的秒数。
    """
    chunks_dir = Path(chunks_dir)
    chunks = list((manifest or {}).get("chunks") or [])
    total_seconds = float((manifest or {}).get("duration") or 0.0)
    if not chunks:
        raise FileNotFoundError(f"音频块清单为空: {chunks_dir}")

    all_segments: list[dict] = []
    failed: dict[str, str] = {}
    for chunk in chunks:
        name = str(chunk.get("name") or "")
        fp = chunks_dir / name
        offset = float(chunk.get("src_start") or 0.0)
        duration = max(0.1, float(chunk.get("src_end") or 0.0) - offset)
        if not fp.exists():
            failed[name] = "音频块文件不存在"
            continue
        try:
            segments = await _transcribe_one(client, fp, duration, language)
        except Exception as exc:  # noqa: BLE001
            # 单个音频块失败不中断整场 ASR，但要记录到覆盖率
            failed[name] = f"{type(exc).__name__}: {exc}"
            print(f"[asr] {name} 转写失败: {exc}")
            continue
        for seg in segments:
            all_segments.append({
                "start": round(offset + float(seg["start"]), 2),
                "end": round(offset + float(seg["end"]), 2),
                "text": (seg.get("text") or "").strip(),
            })

    coverage = build_asr_coverage(chunks, failed, total_seconds)
    if chunks and len(failed) >= len(chunks):
        raise AIError("所有音频块的 ASR 转写均失败，请检查 asr_model 配置或本地服务")
    return all_segments, coverage


async def _transcribe_one(client, file_path: Path, duration: float, language: str) -> list[dict]:
    result = None
    for fmt in ("verbose_json", "json", None):
        try:
            result = await client.transcribe(file_path, language=language,
                                             response_format=fmt)
            break
        except AIError as exc:
            if fmt is not None and exc.status_code in (400, 404, 422):
                continue
            raise

    if not isinstance(result, dict):
        return []

    segments = result.get("segments")
    if segments:
        out: list[dict] = []
        for seg in segments:
            start = float(seg.get("start") or 0)
            end = float(seg.get("end") or 0)
            text = (seg.get("text") or "").strip()
            if text:
                out.append({"start": start, "end": end, "text": text})
        return out

    text = (result.get("text") or "").strip()
    if text:
        # 只有全文、没有时间戳：整块当成一句，精度不足（打轴时会被标记）
        return [{"start": 0.0, "end": duration, "text": text}]
    return []


# ---------------- SRT 字幕文件（附属产物，存视频根目录的日期文件夹） ----------------

_EMOJI_RE = re.compile(
    "[\U0001F300-\U0001FAFF\U00002600-\U000027BF\U0001F000-\U0001F0FF"
    "\U0000FE00-\U0000FE0F\u200D\uFE0F\u2600-\u26FF\u2700-\u27BF]"
)


def clean_subtitle_text(text: str) -> str:
    """字幕文本清理：去表情、句号转逗号做句读、句尾不带句号（保留情感标点 ？！）。"""
    text = _EMOJI_RE.sub("", str(text or ""))
    text = text.replace("。", "，")
    text = re.sub(r"(?<!\d)\.(?!\d)", "，", text)
    text = re.sub(r"[，,]{2,}", "，", text)
    text = re.sub(r"[，,]+$", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def segments_to_srt(segments: list[dict]) -> str:
    """ASR 片段转标准 SRT 字幕文本（可插入视频；无表情，句读+情感标点，不用句号）。"""
    def ts(sec: float) -> str:
        ms = int(round(float(sec) * 1000))
        h, rem = divmod(ms, 3600000)
        m, rem = divmod(rem, 60000)
        s, milli = divmod(rem, 1000)
        return f"{h:02d}:{m:02d}:{s:02d},{milli:03d}"

    blocks = []
    idx = 0
    for seg in segments:
        text = clean_subtitle_text(seg.get("text") or "")
        if not text:
            continue
        idx += 1
        blocks.append(f"{idx}\n{ts(seg['start'])} --> {ts(seg['end'])}\n{text}\n")
    return "\n".join(blocks)


def srt_target_path(video_path: str | Path) -> Path:
    """字幕保存位置：视频同目录的「[创建日期]_视频名」文件夹。"""
    from datetime import datetime

    video = Path(video_path)
    date_str = datetime.now().strftime("%Y-%m-%d")
    folder = video.parent / f"[{date_str}]_{video.stem}"
    return folder / f"{video.stem}.srt"


def write_srt_atomic(video_path: str | Path, segments: list[dict]) -> Path:
    """生成 SRT（原子写），返回保存路径。"""
    import os
    import tempfile

    srt_path = srt_target_path(video_path)
    srt_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(srt_path.parent), prefix=".srt-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8-sig") as f:
            f.write(segments_to_srt(segments))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, srt_path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return srt_path


def save_srt(video_path: str | Path, segments: list[dict]) -> Path:
    """兼容旧接口：把 ASR 结果写成 SRT，返回保存路径。"""
    return write_srt_atomic(video_path, segments)
