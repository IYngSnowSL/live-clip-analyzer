# DSH 执行状态记录

> 状态取值：`pending / implementing / implemented / verified / needs-fix / deferred-with-reason`。
> 证据等级：L1 纯函数 · L2 真实模块 + 假服务 · L3 真实媒体 · L4 真实本地模型 · L5 真实浏览器 ·
> L6 代表性素材 + 完整录播 + 资源/离线联合验收。
> **deferred 与 pending 都是未完成**，不要因为这张表有绿色就认为整体验收通过。

- 分支：`codex/strict-local-inference`
- 本轮基线：`1eb4280`（修复与回归已提交；本文档为随后提交）
- 回归：`python -m unittest discover -s tests -t . -v` → **104 passed, 0 failed, 0 skip**
- 真实配置：`config.local.yaml` 逐字节未改动（测试用哈希断言，密钥从未打印）

## 总任务

| 任务 | 状态 | 提交 | 验证与证据 | 结论与限制 |
|---|---|---|---|---|
| T00 | verified | — | git/HEAD 记录、104 项回归、配置隔离用例 | 基线与配置隔离可证明（L2） |
| T01 | verified | `0e62752` | F01 回归 + 真机覆盖率 100% | 覆盖率链贯通（L1/L2/L3 局部） |
| T02 | implemented | `0e62752` | 请求/认证统一、假运行时顺序与卸载失败用例（L2） | **真实运行时未安装**，L4 缺；真机取消/卸载未测 |
| T03 | verified | `0e62752` | 块内整数 ID、原话证据、预算核算、最终长度、重打合并校验（L1/L2） | 真实模型下的边界质量仍待 L4 |
| T04 | implemented | `0e62752` | 三层身份 + 块账本 + `/recover`（L2） | 真实素材替换、服务重启恢复未实测 |
| T05 | implemented | `0e62752` | 导出暂存/发布、XML 类型校验、R 项回归（L1/L2） | 真实浏览器 L5、HEVC 样本、CI 未做 |
| T06 | deferred-with-reason | — | 磁盘 E: 1098 GB 可用；whisper 程序与权重在位 | `huggingface.co` **不可达（TimeoutError）**，两份 GGUF 无法下载；运行时未安装 |
| T07 | implemented（部分） | `1eb4280` | [真机冒烟](evidence/2026-11-03/real-local-e2e.json) | 真实 Whisper + 真实 FFmpeg 已贯通（L3）；**真实文本模型未接**（L4 缺） |
| T08 | pending | — | — | 依赖 T06；没有真实模型无法做 4B/9B 比较 |
| T09 | pending | — | — | 依赖 T06/T08；长录播、断网、浏览器都未做 |
| T10 | implemented | 本次文档提交 | 本文件 + README/CHANGELOG/ADR-0008 + 默认值同步 | 关闭表如实标注，未完成项未改写成完成 |

## 独立审查缺口

| 编号 | 状态 | 关键证据 | 未覆盖 |
|---|---|---|---|
| F01 覆盖率协议 | verified | 源码 + 回归（ASR src 坐标、只算成功窗口、偏移起点 100%、旧格式 unknown）+ 真机 100% | 长录播累计漂移（L6） |
| F02 块结果分类 | verified | 空结果/协议无效/全无效/截断四种状态回归 | — |
| F03 块内 ID 与证据 | verified | 小数 ID、块外 ID、越界区间、编造原话、reason 假引用全部被拒/摘除 | 真实模型产出质量（L4） |
| F04 策略 fail-closed | verified | 未知 mode 构造即拒绝；none 不发认证；bearer 不借全局密钥；连接测试与任务同源 | — |
| F05 运行时生命周期 | implemented | 假运行时 prepare→generate→release→next-asr；卸载失败阻塞下一阶段；显存预检在锁内 | **真实卸载/取消确认（L4）** |
| F06 身份与缓存 | implemented | 素材/参数变化使身份失效；账本只复用干净成功块；预算装不进上下文会报错 | 真实素材替换、重启恢复（L4/L6） |
| F07 能力探测 | verified | 配置模型 B、列表首项 A 时只测 B，并断言请求体 model=B | 真实服务（L4） |
| F08 长度口径 | verified | 重打只传 min=99999 被拒；对齐 65s 不再越过 60s；默认 target_max 恢复 3600 | 真实素材边界（L3） |
| F09 导出发布 | verified | 临时文件在 .staging；列表排除 .part.mp4 | 取消收尾（L5/L6） |

## 原 22 项与 6 项建议（本轮变化的条目）

| 编号 | 状态 | 说明 |
|---|---|---|
| R01 | verified | 预算/运行时字段进入统一校验；重打先合并完整配置 |
| R05 | verified | 部分/全失败不再落 done（F01/F02） |
| R06 | verified | 空白成功/缺文件/坏输出的状态区分 + 只重算失效块 |
| R08 | verified | 句子对齐、无静音路径、拆分尾段都走最终复核 |
| R09 | verified | 输入给完整起止；输出只接受块内句界 |
| R10 | verified | schema/数值/ID/原话逐条校验；块级失败进入覆盖率 |
| R11 | verified | 自动发现弹幕只接受真实 .xml 文件；批量事务不变 |
| R19 | verified | 并发唯一成品 + 原子发布 + 临时区隔离 |
| R22 | verified | 连接测试与任务共用认证解析，本地 none 不发密钥 |
| E02 | implemented | 有身份/账本/恢复入口；重启恢复未实测 |
| E04 | implemented | 覆盖率、缺失区间、降级/失败数量可见；资源等待与重试统计未做 |
| E06 | implemented | README/CHANGELOG/ADR/默认值已同步 |

其余条目见 [完整审查关闭清单](DSH-acceptance-checklist-2026-11-03.md)，本轮没有改写它们的既有结论。

## 证据与复现

```bat
:: 1) 自动回归（104 项）
python -m unittest discover -s tests -t . -v

:: 2) 真机冒烟（需要 whisper 程序/权重与 ffmpeg，约 30-60 秒）
python -X utf8 tests/manual/real_local_e2e.py
```

- 真机结果：[evidence/2026-11-03/real-local-e2e.json](evidence/2026-11-03/real-local-e2e.json)：
  真实转写 6 句、SRT 321 字符、1 个轴、导出 59,518 字节、覆盖率 100%、LLM 请求无 Authorization。
- 审查复现脚本（`docs/reviews/dsh-review-2026-11-03-repro.py`）断言的是"缺陷存在"，
  本轮**没有**为了让它通过而保留缺陷；对应行为改由 `tests/test_regressions_2026_11_03.py` 反向断言。

## 阻碍与下一步

1. **T06 被网络阻塞**：`huggingface.co` 连接超时（磁盘与运行时位置都已就绪）。
   网络恢复后按 G 节下载两份 GGUF（2.74 GB / 5.68 GB）并核对 SHA-256，再装 llama.cpp 或 Ollama。
2. T02/F05 需要真实运行时的卸载确认：装上后补"卸载后 /api/ps 不再驻留"的实测。
3. T07 的 LLM 半边、T08 的样片比较、T09 的浏览器与长录播都依赖 1 与 2。
4. 真实浏览器（L5）与完整录播（L6）验收在所有模型就位后单独排期。
