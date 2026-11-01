# B 站与 GitHub：本地打轴模型候选清单

核查日期：2026-10-30。面向 live-clip-analyzer、Windows、RTX 2060 SUPER 8GB、32GB RAM。本文是选型研究，未下载或运行任何候选模型；速度、直播梗理解和剪辑质量均未在本机实测。

入口：[DS 交接任务书](../../handoff/DS-local-inference-handoff.md)、[本机模型盘点](local-model-inventory.md)。

## 结论与优先级

1. 保留已有 faster-whisper-large-v2，首先补齐文本分析模型。首轮比较 **Qwen3.5-4B Q4_K_M 与 Qwen3.5-9B Q4_K_M**，不预先认定大模型一定更好。
2. 若新架构在 2060 上兼容性或冷启动表现不理想，加入 **Qwen3-4B-Instruct-2507 / Qwen3-8B** 作兼容性对照。
3. ASR 升级放在第二阶段：先比较现有 Whisper 与 large-v3-turbo；再按识别错误类型考虑 Qwen3-ASR 或 SenseVoice。更换 ASR 必须同时验收时间戳，不只比较文字。
4. 对齐、说话人、向量去重、OCR、视觉理解均为候选增强，不是严格本地化的必装项。Q9 的“全部问题”指已有审查报告，不等于把本清单每种模型都接入。

以上排序是结合本机资源和项目需求作出的建议，不是官方排名。

## 一、文本分析：替代当前云端 LLM

| 候选 | 项目用途与定位 | 本机代价、接入条件 | 官方依据 |
|---|---|---|---|
| Qwen3.5-4B，Q4_K_M | 首轮较小候选；精彩片段选择、标题、理由与 JSON | Ollama 对应包标注 3.3GB；还需要上下文与运行缓冲。先测短上下文，再增加窗口 | [模型卡](https://huggingface.co/Qwen/Qwen3.5-4B)、[明确量化标签](https://ollama.com/library/qwen3.5:4b-q4_K_M) |
| Qwen3.5-9B，Q4_K_M | 首轮较大候选；检验质量收益 | 对应包标注 6.6GB，当前空闲显存不足以直接保证全 GPU 运行；可能需要卸载其他模型、缩短上下文或 CPU 分担 | [模型卡](https://huggingface.co/Qwen/Qwen3.5-9B)、[明确量化标签](https://ollama.com/library/qwen3.5:9b-q4_K_M) |
| Qwen3-4B-Instruct-2507 | 非思考模型对照；有利于控制输出格式和等待时间 | 需单独获取匹配的量化权重；不能用本机 ComfyUI 的 Qwen3 编码器代替 | [官方系列与模型链接](https://github.com/QwenLM/Qwen3) |
| Qwen3-8B | 新架构运行不顺时的兼容性备选 | 仍须量化和测量上下文成本；不要照搬 Qwen3.5 的思考开关 | [官方仓库](https://github.com/QwenLM/Qwen3) |
| Qwen3-14B | 4B/8B/9B 质量不足时的本地升级候选 | 8GB 单卡按 CPU/GPU 混合方案评估；先释放内存，允许更慢，不承诺隔夜一定完成 | [官方尺寸列表](https://github.com/QwenLM/Qwen3) |
| Qwen3.8-27B | 后备研究项，了解较新大模型路线 | 不作为本机首选；32GB 总内存不代表有足够空闲内存。须先做容量预算，不能因“质量优先”直接部署 | [当前系列仓库](https://github.com/QwenLM/Qwen3.8)、[模型卡](https://huggingface.co/Qwen/Qwen3.8-27B) |

注意版本：原 `QwenLM/Qwen3.5` 地址本次访问重定向到 `QwenLM/Qwen3.8`；官方 README 仍记载 Qwen3.5 的 4B/9B。DS 应固定**具体模型 ID、权重 revision/hash、量化格式和运行时版本**，不要以仓库的新标题替换既定模型。不存在本文已确认的“Qwen3.5-14B”候选；这里的 14B 是 Qwen3。

Qwen3.5 官方模型卡要求用模板/API 参数控制思考，不能假定 Qwen3 的 `/no_think` 或 `/nothink` 提示词对它有效。模型卡示例的超长上下文、BF16 和服务端启动参数不是 2060 SUPER 的推荐配置。具体运行时要验证其模板、reasoning 字段、JSON 和超时行为。[官方说明](https://huggingface.co/Qwen/Qwen3.5-4B)

Ollama 模型包大小不等于 GPU 显存需求，也不等于纯 GGUF 单文件大小。明确选择 Windows/CUDA 能用的量化产物；不要选择仅适合 Apple Silicon 的 MLX 包。[标签页](https://ollama.com/library/qwen3.5/tags)

## 二、语音识别与时间轴

| 候选 | 可能用途 | 迁移成本与验收重点 | 官方依据 |
|---|---|---|---|
| Whisper large-v2（已有） | 当前转写基准 | 保留原始音频时间坐标，先修复缓存重试与偏移问题；本轮未重新执行 GPU 转写 | [Whisper](https://github.com/openai/whisper)、[faster-whisper](https://github.com/SYSTRAN/faster-whisper) |
| Whisper large-v3 / large-v3-turbo | 同家族质量与速度对照 | 使用匹配的 CTranslate2 转换权重；turbo 不是“所有场景更准”。先核对现有 XXL 版本支持情况 | [Whisper](https://github.com/openai/whisper)、[faster-whisper](https://github.com/SYSTRAN/faster-whisper) |
| Qwen3-ASR-0.6B / 1.7B | 中文、多语种、歌曲场景的独立对照 | 新增本地 ASR 适配器；需要对齐时评估配套 ForcedAligner。项目里的远端 1.7B 名称不表示本机已有权重 | [官方代码与模型入口](https://github.com/QwenLM/Qwen3-ASR) |
| SenseVoiceSmall | 语音文字、情绪和声学事件辅助 | 不可把情绪标签直接当“精彩程度”。版本和调用方式影响时间戳结构；说话人标签需要额外组件 | [官方仓库](https://github.com/QwenAudio/SenseVoice) |
| Fun-ASR-Nano-2512 / MLT-Nano | 中文、方言或更多语言的备选 | 两种 checkpoint 语言覆盖不同；时间戳、运行时和依赖必须按实际选项核对，不因安装 FunASR 就认为模型已经齐全 | [FunASR 模型表](https://github.com/modelscope/FunASR) |
| FireRedASR2-AED / FireRedASR2S | 中文、方言、唱歌识别的后备实验 | 项目包含 ASR/VAD/LID/标点多个组件，不能全部混算为一个模型；确认 Windows 和精细时间戳适配后再选 | [当前官方仓库](https://github.com/FireRedTeam/FireRedASR2S)、[旧版入口](https://github.com/FireRedTeam/FireRedASR) |
| Qwen3-ForcedAligner-0.6B | 将文字对齐到音频，辅助精确字幕/切点 | 是对齐器，不是找精彩片段的 LLM；转写错误不能靠对齐自动修正。输出单位转换、分块全局偏移须测试 | [官方用法](https://github.com/QwenLM/Qwen3-ASR) |

保留完整的 `start/end/text` 和可选 `words` 中间结构，让不同 ASR 适配器输出同一协议；不要让后续打轴逻辑直接依赖某一家模型的原始返回格式。

## 三、按需要增加的辅助模型

| 候选/组件 | 可能用途 | 为什么不是第一阶段必装 | 官方来源 |
|---|---|---|---|
| Silero VAD | 语音活动检测，减少无声片段处理 | 本机已随多个工具附带；先查当前引擎实际使用哪一版本 | [Silero VAD](https://github.com/snakers4/silero-vad) |
| CAM++ / pyannote 本地说话人流程 | 多人对话的匿名说话人分组 | 不是识别人名；重叠说话与聚类误差需要单独验收。pyannote 本地模型与托管服务必须区分，并关闭不需要的遥测 | [FunASR](https://github.com/modelscope/FunASR)、[pyannote](https://github.com/pyannote/pyannote-audio) |
| Qwen3-Embedding-0.6B | 相似候选去重、话题检索 | 不能生成标题/理由，也不能替代 LLM。先证明现有规则去重不够再增加 | [官方仓库](https://github.com/QwenLM/Qwen3-Embedding) |
| PP-OCRv5 系列 | 以后需要从画面提取字幕或界面文字 | 当前主流程不依赖画面；OCR 结果也不等于视觉剧情理解 | [PaddleOCR](https://github.com/PaddlePaddle/PaddleOCR) |
| Qwen3-VL-4B / 8B | 将来的关键帧内容理解 | 当前没有视觉推理链路，增加后还要设计抽帧、图像 token 预算与 GPU 调度，不在首轮实施范围 | [Qwen3-VL](https://github.com/QwenLM/Qwen3-VL) |
| 已有 UVR / Kim_Vocal_2 | 严重 BGM 干扰时的人声预处理实验 | 分离可能损伤声音线索，必须保留原音频，并比较转写改进与额外耗时 | 本机盘点中的实际文件；不预先承诺识别提升 |

## 四、运行工具与可参考的项目

- **Ollama**：优先评估的本地服务；OpenAI 兼容接口便于替换当前文本端点。关闭云功能，模型切换时主动卸载。`keep_alive` 是原生接口的控制项，不能假定项目当前的 `/v1/chat/completions` 会直接支持相同参数。[兼容接口](https://docs.ollama.com/api/openai-compatibility)、[云开关与卸载](https://docs.ollama.com/faq)
- **llama.cpp**：备选运行时，可显式管理量化、CPU/GPU 分配、上下文、结构化输出和服务进程生命周期。[server 文档](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md)
- **Faster-Whisper-XXL / faster-whisper / whisper.cpp**：是运行工具/实现，不是模型名称。本机现有 large-v2 使用 CTranslate2；另两份 small 使用 GGML，不能直接混用路径。[XXL](https://github.com/Purfview/whisper-standalone-win)、[faster-whisper](https://github.com/SYSTRAN/faster-whisper)、[whisper.cpp](https://github.com/ggml-org/whisper.cpp)
- **WhisperX**：参考词级对齐和说话人流程，需额外模型与依赖；不是无需改动的 Whisper 替换件。[项目](https://github.com/m-bain/whisperX)
- **VideoCaptioner、VideoLingo、AutoClip**：分别参考字幕处理、字幕工作流和自动切片交互；不据“开源/本地 UI”认定其所有推理都本地，也不直接复制整套实现。[VideoCaptioner](https://github.com/WEIFENG2333/VideoCaptioner)、[VideoLingo](https://github.com/Huanshere/VideoLingo)、[AutoClip](https://github.com/zhouxiaoka/autoclip)

适配本机时单独测量冷启动和热请求。llama.cpp 上有 RTX 2060 / Qwen3.5-4B 冷启动慢的用户报告，该 issue 本次核查为 closed；它是需要验证的线索，不是本机一定发生或当前版本仍有问题的结论。[具体 issue](https://github.com/ggml-org/llama.cpp/issues/29513)

## 五、B 站学习清单

搜索后通过 B 站公开 `x/web-interface/view` 接口验证了 10 个视频的 BV、标题、作者、发布时间。网页抓取曾返回 412，公开元数据接口返回成功。**仅核实元数据与简介，未观看视频、未下载整合包、未复现性能。** 下表标题为便于阅读的缩写，原始标题、时间与接口 URL 在 [bilibili-metadata.json](bilibili-metadata.json)。

<!-- BILIBILI_TABLE -->

| 视频 | UP 主 | 发布日（北京时间） | 本项目阅读目的 |
|---|---|---|---|
| [Qwen3.5 小模型横向评测：9B vs 4B vs 2B vs 0.8B，谁才是本地部署性价比之王？](https://www.bilibili.com/video/BV1FLPhzEERF/) | 课代表大卫 | 2026-03-07 | 优先：4B/9B 对照方法 |
| [Qwen3-ASR 本地部署！轻量级语音转文字！低显存可用！](https://www.bilibili.com/video/BV1kB6bBnEV1/) | FutureAI实验室 | 2026-02-02 | 备选：中文 ASR 部署 |
| [人人都能玩! Qwen3最强开源模型保姆级本地部署教程](https://www.bilibili.com/video/BV1mDGCznEP1/) | AI博士嗨嗨 | 2025-04-29 | 优先：Ollama 入门与模型目录 |
| [whisper-large-v3-turbo极速生成字幕,一键翻译字幕,双语字幕翻译,OpenAI出品,音频转写srt,听懂老湿们在说啥](https://www.bilibili.com/video/BV1LZxDe4Eje/) | 刘悦的技术博客 | 2024-10-04 | ASR 升级备选，标题速度未经本机验证 |
| [【AI语音】超强语音转文本SenseVoice，全网最详细本地安装+入门使用教程！1小时音频转文本只需30s，超级快！\| 语音转文本 \| SensenVoice](https://www.bilibili.com/video/BV1Mi421a7Wm/) | 与AI同行1996 | 2024-07-26 | ASR 备选，旧教程须核对版本 |
| [PotPlayer语音翻译再进化！（whisper语音识别+Ollama本地部署大模型翻译)](https://www.bilibili.com/video/BV1XBqyYLE7y/) | 复变的兔子洞 | 2024-12-11 | 优先：Whisper 与本地文本模型串联 |
| [本地部署Qwen3小参数版本实测：并非鸡肋 实测多个本地部署模型对比](https://www.bilibili.com/video/BV1DrVwzgEAo/) | 程序员寒山 | 2025-05-04 | 补充：小模型比较方法 |
| [8G显存 运行Qwen3.5-35B-A3B 榨干电脑性能](https://www.bilibili.com/video/BV1vkw4zxEtP/) | 我爱吃娃娃雪糕 | 2026-03-14 | 高成本参考，不作 8GB 可用保证 |
| [分享Qwen3-vl-8B本地部署整合包，8G显存可用，最好用的多模态大模型，支持50系显卡](https://www.bilibili.com/video/BV1jHqzBwEz5/) | AI剪辑助手 | 2025-12-20 | 未来视觉扩展，不列为首轮必装 |
| [Nosub开发记录EP26接入SenseVoice和FireRedASR，Whisper等离线语音识别](https://www.bilibili.com/video/BV141GtzzEuG/) | mo2cc | 2025-04-30 | 字幕工具工程实现参考 |

<!-- END_BILIBILI_TABLE -->

优先看 4B/9B 对照、Ollama 基础部署、Whisper+本地文本模型串联三类；ASR 替换教程其次。35B/8GB 视频只用于理解 CPU/GPU 分担的思路，不能以其标题判定本机可用；VL 教程属于未来扩展。教程中的网盘包、推广 API、在线翻译和默认云端回退均不自动纳入本项目方案。

## 六、GitHub 元数据与检索范围

通过公开 API 获取，未使用项目或 GitHub 凭据。先尝试了 `gh auth status`，沙箱中报告认证不可用；随后使用公开 API 完成主要查询，未修改登录状态。检索覆盖产品名、speech-recognition topic、本地兼容接口、“自动剪辑”“直播 切片”，并过滤与任务无关的书籍聚合、搜索污染结果和纯下载/录制工具。

`pushed_at` 为仓库推送时间（UTC），不是最新正式发布日，也不是逐条提交审计。Star 仅表示关注度。以下为成功读取 API 的条目；失败请求保留在 JSON 中，未用猜测数字补齐。[原始 JSON](github-metadata.json)、[CSV](github-metadata.csv)。

<!-- GITHUB_TABLE -->

| 仓库 | Star | 语言 | API 许可证标识 | 最近推送 UTC | 状态提示 |
|---|---:|---|---|---|---|
| [QwenLM/Qwen3.8](https://github.com/QwenLM/Qwen3.8) | 4349 | 未检测 | Apache-2.0 | 2026-08-17 | 未标记归档 |
| [QwenLM/Qwen3-ASR](https://github.com/QwenLM/Qwen3-ASR) | 3797 | Python | Apache-2.0 | 2026-06-26 | 未标记归档 |
| [QwenAudio/SenseVoice](https://github.com/QwenAudio/SenseVoice) | 9635 | C | MIT | 2026-09-30 | 未标记归档 |
| [modelscope/FunASR](https://github.com/modelscope/FunASR) | 20886 | Python | MIT | 2026-10-28 | 未标记归档 |
| [openai/whisper](https://github.com/openai/whisper) | 111578 | Python | MIT | 2026-08-31 | 未标记归档 |
| [ggml-org/llama.cpp](https://github.com/ggml-org/llama.cpp) | 132834 | C++ | MIT | 2026-10-30 | 未标记归档 |
| [ollama/ollama](https://github.com/ollama/ollama) | 185336 | Go | MIT | 2026-10-30 | 未标记归档 |
| [Purfview/whisper-standalone-win](https://github.com/Purfview/whisper-standalone-win) | 3227 | 未检测 | API 未识别，需看具体许可证 | 2025-11-07 | 未标记归档 |
| [m-bain/whisperX](https://github.com/m-bain/whisperX) | 24945 | Python | BSD-2-Clause | 2026-10-22 | 未标记归档 |
| [snakers4/silero-vad](https://github.com/snakers4/silero-vad) | 10563 | Python | MIT | 2026-10-22 | 未标记归档 |
| [pyannote/pyannote-audio](https://github.com/pyannote/pyannote-audio) | 10730 | Jupyter Notebook | MIT | 2026-10-25 | 未标记归档 |
| [PaddlePaddle/PaddleOCR](https://github.com/PaddlePaddle/PaddleOCR) | 91988 | Python | Apache-2.0 | 2026-09-16 | 未标记归档 |
| [QwenLM/Qwen3-VL](https://github.com/QwenLM/Qwen3-VL) | 20149 | Jupyter Notebook | Apache-2.0 | 2026-01-30 | 未标记归档 |
| [FireRedTeam/FireRedASR](https://github.com/FireRedTeam/FireRedASR) | 2012 | Python | Apache-2.0 | 2026-02-25 | 未标记归档 |
| [ggml-org/whisper.cpp](https://github.com/ggml-org/whisper.cpp) | 54796 | C++ | MIT | 2026-10-30 | 未标记归档 |
| [Huanshere/VideoLingo](https://github.com/Huanshere/VideoLingo) | 19005 | Python | Apache-2.0 | 2026-09-30 | 未标记归档 |
| [WEIFENG2333/VideoCaptioner](https://github.com/WEIFENG2333/VideoCaptioner) | 16409 | Python | GPL-3.0 | 2026-09-12 | 未标记归档 |
| [QwenLM/Qwen3](https://github.com/QwenLM/Qwen3) | 27694 | Python | API 未识别，需看具体许可证 | 2026-01-09 | 未标记归档 |
| [SYSTRAN/faster-whisper](https://github.com/SYSTRAN/faster-whisper) | 26322 | Python | MIT | 2026-10-25 | 未标记归档 |
| [zhouxiaoka/autoclip](https://github.com/zhouxiaoka/autoclip) | 9870 | Python | MIT | 2026-10-30 | 未标记归档 |
| [FireRedTeam/FireRedASR2S](https://github.com/FireRedTeam/FireRedASR2S) | 728 | Python | Apache-2.0 | 2026-06-02 | 未标记归档 |
| [QwenLM/Qwen3-Embedding](https://github.com/QwenLM/Qwen3-Embedding) | 2058 | Python | API 未识别，需看具体许可证 | 2025-09-30 | 超过一年未推送，复核维护状态 |

<!-- END_GITHUB_TABLE -->

仓库许可证与模型权重许可证分开核对；API 的空 license 不等于可以任意使用。VideoCaptioner 的 GPL-3.0 标识意味着 DS 不能把它的代码直接并入本项目后仍假设原 MIT 分发安排不受影响；具体复用方式须另行核对。量化发布者也不等于原模型作者。超过一年没有推送的条目标注复核，不凭这一项就断言停止维护。所有候选均**未逐个克隆实测可运行性**。

## 七、部署前必须完成的核查

1. 固定权重来源、版本、量化、校验值和许可证；记录实际磁盘目录。不要把权重放进 Git。
2. 准备阶段下载齐 tokenizer、模板、配置、VAD/对齐等依赖；运行阶段禁止自动下载和云端回退。
3. 先建立同一份人工标注样片；ASR 对比固定音频，LLM 对比固定转写。冷启动与热请求分开测量。
4. 检验 JSON 有效性、原文引用、时间边界、漏选/误选、人工修正量和资源峰值；不能拿通用榜单代替项目验收。
5. 只部署一个主要文本运行时；4B 与较大模型按顺序测试，Whisper/LLM 跨任务串行占用 GPU。
6. 运行中断开外网仍能完成本地任务；同时检查网络记录，确保没有失败后的远端请求或素材外发尝试。
