# DSH 执行状态记录

> 状态取值：`pending / implementing / implemented / verified / needs-fix / deferred-with-reason`。
> 证据等级：L1 纯函数 · L2 真实模块 + 假服务 · L3 真实媒体 · L4 真实本地模型 · L5 真实浏览器 ·
> L6 代表性素材 + 完整录播 + 资源/离线联合验收。
> **implementing / pending / deferred 都是未完成**，不要因为表里有绿色就认为整体验收通过。

- 分支：`codex/strict-local-inference`
- 回归：`python -m unittest discover -s tests -t . -v` → **130 passed, 0 failed, 0 skip**
  （有 ffmpeg 时含 3 项真实媒体 L3；没有则跳过并标注）
- 真实配置：`config.local.yaml` 逐字节未改动（哈希断言，密钥从未打印）

## 总任务

| 任务 | 状态 | 验证与证据 | 结论与限制 |
|---|---|---|---|
| T00 | verified | git/HEAD 记录、130 项回归、配置隔离用例 | 基线与隔离可证明（L2） |
| T01 | verified | F01 回归 + 真机覆盖率 100% | 覆盖率链贯通（L1/L2/L3） |
| T02 | implemented | 请求/认证统一、假运行时顺序与卸载失败、托管运行时**就绪确认**（L2） | 真实运行时仍未安装，L4 缺 |
| T03 | verified | 块内整数 ID、原话证据、预算核算、最终长度、重打合并校验（L1/L2） | 真实模型下的边界质量待 L4 |
| T04 | implemented | 三层身份 + 块账本 + `/recover`（L2） | 真实素材替换、重启恢复未实测 |
| T05 | implemented | 真实媒体 3 项（L3）+ 前端延迟响应/弹幕来源/覆盖率面板 10 条（node:vm 驱动真实 app.js，含 2 条反向对照）+ CI workflow | 真实浏览器 L5、CI 未在 GitHub 实跑、取消收尾未测 |
| T06 | implementing | 4B 权重按固定 SHA-256 从 ModelScope 镜像下载（断点续传，完成即校验）；`tools/fetch_models.py` | **运行时拿不到**：GitHub 资产约 0.04 MB/s、无 Windows wheel、无 CMake/MSVC |
| T07 | implemented（部分） | [真机冒烟](evidence/2026-11-03/real-local-e2e.json)：真实 Whisper + 真实 FFmpeg + 模拟 LLM | 文本模型仍是模拟（L4 缺） |
| T08 | pending | — | 依赖 T06/T07 的真实模型 |
| T09 | implementing | [断网等价验证](evidence/2026-11-03/offline-e2e.json)：0 次非回环尝试 | 物理断网、长录播、浏览器 L5 未做 |
| T10 | implemented | 本文件 + README/CHANGELOG/ADR-0008 + 默认值同步 | 未完成项如实保留 |

## 独立审查缺口

| 编号 | 状态 | 关键证据 | 未覆盖 |
|---|---|---|---|
| F01 覆盖率协议 | verified | 回归 + 真机 100% + 偏移起点用例 | 长录播累计漂移（L6） |
| F02 块结果分类 | verified | 空/协议无效/全无效/截断四种状态 | — |
| F03 块内 ID 与证据 | verified | 小数 ID、块外 ID、越界、编造原话、假引用全部被拒 | 真实模型产出质量（L4） |
| F04 策略 fail-closed | verified | 未知 mode 拒绝；none 不发认证；bearer 不借全局密钥 | — |
| F05 运行时生命周期 | implemented | 假运行时顺序 + 卸载失败阻塞；托管运行时轮询 `/health`/`/models` 确认就绪（L2） | **真实卸载确认（L4）** |
| F06 身份与缓存 | implemented | 身份失效、账本只复用干净成功块、预算装不下会报错 | 真实素材替换、重启恢复（L4/L6） |
| F07 能力探测 | verified | 只测配置模型，断言请求体 model=配置值 | 真实服务（L4） |
| F08 长度口径 | verified | 重打只传 min=99999 被拒；对齐不越 60s；默认 3600 | — |
| F09 导出发布 | verified | 临时文件在 .staging；列表排除 .part.mp4 | 取消收尾（L5/L6） |

## 原 22 项与 6 项建议（本轮变化的条目）

| 编号 | 状态 | 说明 |
|---|---|---|
| R07 | verified | 31 秒真实素材切 3 块，坐标精确为 (0,15)/(15,30)/(30,31)（L3） |
| R20 | verified | HEVC 源实际转码成 H.264/AAC；H.264 源走 copy（L3） |
| E01 | implemented | 130 项回归 + `.github/workflows/ci.yml`；CI 未在 GitHub 实跑 |
| R12 | verified | 迟到响应 3 种场景（含 A→B→A）均被令牌/任务校验拦下；反向对照证明用例有效 |
| R13 | verified | 手动优先、自动清空、多选不共用、切视频保留（4 条） |
| E02 | implemented | 身份/账本 + @@/recover@@ 端点（4 条用例：可恢复、运行中拒绝、冲突、404） |
| R01/R05/R06/R08/R09/R10/R11/R19/R22 | verified | 见 v0.6.1 提交与回归 |
| E02/E04/E06 | implemented | 身份/账本/恢复入口、覆盖率可见、文档同步 |

其余条目见 [完整审查关闭清单](DSH-acceptance-checklist-2026-11-03.md)。

## 证据与复现

`@bat
:: 1) 自动回归（130 项；有 ffmpeg 时含真实媒体 L3）
python -m unittest discover -s tests -t . -v

:: 2) 真机冒烟（真实 Whisper + 真实 FFmpeg + 模拟 LLM）
python -X utf8 tests/manual/real_local_e2e.py

:: 3) 断网等价验证（非回环连接一律拦截）
python -X utf8 tests/manual/offline_e2e.py

:: 4) 下载并校验固定权重（断点续传）
python -X utf8 tools/fetch_models.py 4b --dest E:/AIModels/live-clip-analyzer --threads 16
`@

证据文件：

- [real-local-e2e.json](evidence/2026-11-03/real-local-e2e.json)：真实转写 6 句、SRT 321 字符、
  1 个轴、导出 59,518 字节、覆盖率 100%、LLM 请求无 Authorization
- [offline-e2e.json](evidence/2026-11-03/offline-e2e.json)：非回环尝试 0 次，流水线 exit 0
- [real-media-l3.txt](evidence/2026-11-03/real-media-l3.txt)：HEVC 转码 / 多块坐标
- [model-fetch-status.json](evidence/2026-11-03/model-fetch-status.json)：权重下载进度与运行时阻碍

## 阻碍与下一步

1. **T06 卡在"运行时"而不是"权重"**：4B 权重可从 ModelScope 镜像下载并按 SHA-256 校验
   （与任务书值一致），但本机拿不到推理程序——
   GitHub release 资产实测约 0.04 MB/s（287 MB CUDA 包需约 2 小时），
   `llama-cpp-python` 无 Windows 预编译 wheel，本机没有 CMake/MSVC
   （只有 mingw gcc）。
2. 运行时到位后：`llama-server -m <gguf> --host 127.0.0.1 --port 8080 -c 8192`，
   把 `inference.runtime` 设成 `managed` 并填 `runtime_command`，
   即可补 F05 的真实卸载确认与 T07 的 L4 验收。
3. T08 需要 4B 与 9B 两份权重 + 真实样片；T09 需要长录播与真实浏览器。
