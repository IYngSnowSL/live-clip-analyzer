# 2026-11-03 验证证据

## real-local-e2e.json

一次**真机**冒烟，由 `tests/manual/real_local_e2e.py` 生成（不进自动测试发现）。

| 项目 | 实际值 |
|---|---|
| 视频 | 12 秒合成视频（黑底 + SAPI 合成英文语音，H.264/AAC） |
| 转写 | 真实 GPU Whisper（faster-whisper-xxl + large-v2，CUDA）→ 6 句 |
| 字幕 | 真实 SRT，321 字符 |
| 打轴 | 本地假 OpenAI 服务返回 1 个内容点 → 1 个轴 |
| 导出 | 真实 FFmpeg 快切，59,518 字节 MP4 |
| 覆盖率 | 转写 100%、内容分析 100%，任务状态 `done` |
| 认证 | 发往本机服务的请求**没有** `Authorization` 头（auth_mode=none） |

### 它证明了什么

- 真实语音 → 真实字幕 → 音频清单坐标 → 覆盖率 → SRT → 打轴 → 导出 这条链能跑通
- 严格本地边界下，本机服务不会收到云密钥
- 覆盖率协议在真实数据上给出 100% 而不是 0%/93%

### 它**没有**证明什么

- 本地文本模型的**质量与速度**（本次是模拟 LLM）
- 长录播的偏移、显存峰值、取消/重启恢复
- 真实浏览器交互（L5）

复现命令：

```bat
python -X utf8 tests/manual/real_local_e2e.py
```

依赖：本机 whisper 程序与 large-v2 权重、`D:/ffmpeg/ffmpeg-master-latest-win64-gpl-shared/bin`、
Windows 语音合成语音包（用于生成测试音频）。
