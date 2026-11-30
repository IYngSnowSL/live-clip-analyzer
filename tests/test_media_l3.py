"""真实媒体（L3）回归：编码判定 / 转码 / 多块清单坐标。

没有 ffmpeg 时整组跳过（CI 用合成输入 + 模拟 AI，不依赖 GPU 与 ffmpeg）。
本机 ffmpeg 路径通过 LCA_FFMPEG 环境变量或默认位置探测。
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import unittest
from pathlib import Path

FFMPEG_CANDIDATES = [
    os.environ.get("LCA_FFMPEG", ""),
    r"D:\ffmpeg\ffmpeg-master-latest-win64-gpl-shared\bin\ffmpeg.exe",
    shutil.which("ffmpeg") or "",
]


def _ffmpeg() -> str:
    for candidate in FFMPEG_CANDIDATES:
        if candidate and Path(candidate).exists():
            return candidate
    return ""


FFMPEG = _ffmpeg()
FFPROBE = str(Path(FFMPEG).with_name("ffprobe.exe")) if FFMPEG else ""


def _run(args: list[str], timeout: float = 300) -> subprocess.CompletedProcess:
    return subprocess.run(args, capture_output=True, timeout=timeout)


def _probe(path: Path) -> dict:
    proc = _run([FFPROBE, "-v", "quiet", "-print_format", "json",
                 "-show_format", "-show_streams", str(path)])
    return json.loads(proc.stdout.decode("utf-8", "ignore"))


def _codecs(info: dict) -> tuple[str, str]:
    video = audio = ""
    for stream in info.get("streams", []):
        if stream.get("codec_type") == "video" and not video:
            video = stream.get("codec_name", "")
        elif stream.get("codec_type") == "audio" and not audio:
            audio = stream.get("codec_name", "")
    return video, audio


@unittest.skipUnless(FFMPEG, "本机没有 ffmpeg，跳过真实媒体用例")
class RealMediaTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # 让 ffmpeg_utils 能通过 shutil.which 找到 ffmpeg
        os.environ["PATH"] = str(Path(FFMPEG).parent) + os.pathsep + os.environ.get("PATH", "")
        from tests.support import Workspace
        cls.ws = Workspace().activate()
        cls.work = cls.ws.root / "media"
        cls.work.mkdir(parents=True, exist_ok=True)

    @classmethod
    def tearDownClass(cls):
        cls.ws.cleanup()

    def _make_video(self, name: str, duration: float, video_codec: str) -> Path | None:
        out = self.work / name
        args = [FFMPEG, "-y",
                "-f", "lavfi", "-i", f"testsrc=size=320x240:rate=10:duration={duration}",
                "-f", "lavfi", "-i", f"sine=frequency=440:duration={duration}",
                "-c:v", video_codec]
        if video_codec == "libx265":
            args += ["-x265-params", "log-level=none"]
        args += ["-c:a", "aac", "-shortest", str(out)]
        proc = _run(args)
        return out if proc.returncode == 0 and out.exists() else None

    def test_h264_is_copied_and_hevc_is_transcoded(self):
        from app.services.ffmpeg_utils import convert_to_mp4

        h264 = self._make_video("src_h264.mp4", 2, "libx264")
        self.assertIsNotNone(h264, "生成 H.264 样本失败")
        report = asyncio.run(convert_to_mp4(h264, self.work / "out_h264.mp4"))
        self.assertEqual(report["mode"], "copy")
        self.assertEqual(_codecs(_probe(Path(report["path"])))[0], "h264")

        hevc = self._make_video("src_hevc.mp4", 2, "libx265")
        if hevc is None:
            self.skipTest("本机 ffmpeg 没有 libx265 编码器")
        self.assertEqual(_codecs(_probe(hevc))[0], "hevc")
        report = asyncio.run(convert_to_mp4(hevc, self.work / "out_hevc.mp4"))
        self.assertEqual(report["mode"], "transcode",
                         "HEVC 不能被当成可播直接 copy（R20）")
        video_codec, audio_codec = _codecs(_probe(Path(report["path"])))
        self.assertEqual(video_codec, "h264")
        self.assertIn(audio_codec, ("aac", ""))

    def test_multichunk_manifest_keeps_source_coordinates(self):
        from app.services.ffmpeg_utils import extract_audio_chunks

        src = self._make_video("long.mp4", 31, "libx264")
        self.assertIsNotNone(src)
        out_dir = self.work / "chunks"
        manifest = asyncio.run(extract_audio_chunks(src, out_dir, chunk_seconds=15,
                                                    concurrency=2))
        chunks = manifest["chunks"]
        self.assertEqual(len(chunks), 3, chunks)
        self.assertEqual([(c["src_start"], c["src_end"]) for c in chunks],
                         [(0.0, 15.0), (15.0, 30.0), (30.0, 31.0)])
        self.assertAlmostEqual(manifest["duration"], 31.0, delta=0.3)
        for chunk in chunks:
            path = out_dir / chunk["name"]
            self.assertTrue(path.exists() and path.stat().st_size > 0, path)

        # 不按编码后容器时长累加：清单里的坐标就是源媒体坐标
        for chunk in chunks:
            self.assertLessEqual(chunk["src_end"], manifest["duration"] + 0.01)

    def test_tail_chunk_shorter_than_one_second_is_kept(self):
        from app.services.ffmpeg_utils import plan_chunks

        chunks = plan_chunks(30.5, 15)
        self.assertEqual(len(chunks), 3)
        self.assertAlmostEqual(chunks[-1]["src_start"], 30.0)
        self.assertAlmostEqual(chunks[-1]["src_end"], 30.5)

    def test_pcm_segmentation_preserves_delayed_audio_and_repartitions(self):
        import wave
        from app.services.ffmpeg_utils import extract_audio_chunks

        src = self.work / "delayed-audio.mp4"
        result = _run([
            FFMPEG, "-y", "-f", "lavfi", "-i", "color=s=160x90:r=10:d=3.4",
            "-itsoffset", "0.7", "-f", "lavfi", "-i", "sine=frequency=440:duration=2.5",
            "-c:v", "libx264", "-c:a", "aac", str(src),
        ])
        self.assertEqual(result.returncode, 0, result.stderr)
        out = self.work / "pcm-chunks"
        manifest = asyncio.run(extract_audio_chunks(src, out, chunk_seconds=1, audio_format="wav"))
        self.assertEqual(len(manifest["chunks"]), 4)
        first = out / manifest["chunks"][0]["name"]
        with wave.open(str(first), "rb") as stream:
            self.assertEqual((stream.getframerate(), stream.getnframes()), (16000, 16000))
            self.assertEqual(stream.readframes(8000), bytes(16000))
            self.assertTrue(any(stream.readframes(8000)), "延迟开声之后仍应存在音频")
        repacked = asyncio.run(extract_audio_chunks(src, out, chunk_seconds=2, audio_format="wav"))
        self.assertEqual(len(repacked["chunks"]), 2)
        with wave.open(str(first), "rb") as stream:
            self.assertEqual(stream.getnframes(), 32000)
        self.assertEqual(len(list(out.glob("*.wav"))), 2)


if __name__ == "__main__":
    unittest.main()
