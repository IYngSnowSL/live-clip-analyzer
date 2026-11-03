# 当前缺失模型与推荐清单

查询日期：2026-11-03。依据：当前项目审查、10 月 31 日全盘模型清单、本次常见模型目录/PATH 复查，以及 Hugging Face 官方模型卡和公开模型/文件 API。只查询元数据，没有下载权重、安装运行时或执行推理。

## 核心缺口

**必须补齐的是用于字幕内容分析的本地指令模型。** 它负责选择精彩片段、解释素材用途、生成标题、关联原话与句子 ID。当前没有发现已部署、可直接用于此项目的本地 Chat/Instruct 服务。

另一个缺口是本地文本运行时及其生命周期适配器（例如 llama.cpp 或 Ollama），它不是模型。仅下载 GGUF 不能替代这一层；DSH 仍须完成严格本地请求出口、加载/卸载、取消与显存协调。

本机已有 `D:\AdobE\VideoCaptioner\AppData\models\faster-whisper-large-v2\model.bin` 和配套 XXL 程序，本次复查文件仍存在，因此不需要为了切断云端而立即换 ASR。本轮未执行真实转写，文件存在不等于运行验收完成。

ComfyUI 的 `qwen_3_4b.safetensors` 与 `qwen_3_06b_base.safetensors` 是此前核实的绘图文本编码器资源，不能按名称认定为可直接替换 Chat 服务的完整指令模型。当前任务也不要求另装视觉/OCR/embedding 模型。

范围说明：本次没有重新做第三次全盘扫描；“未发现部署”结合了此前全盘证据和本次常见目录/PATH 检查，不断言任意改名目录绝对不存在权重。

## 推荐顺序与精确 GGUF

原模型来自 Qwen，下面 GGUF 量化由 Unsloth 发布；不能将量化仓库称为 Qwen 官方原始权重。表中 GB 是十进制文件大小，**不是运行显存需求**。具体 revision 与文件 SHA-256 见 [本次 API 证据](model-selection-2026-11-03-evidence.json)。

| 次序 | 模型/精确文件 | 文件大小 | 选择理由与限制 |
|---|---|---:|---|
| 首轮较小模型 | `unsloth/Qwen3.5-4B-GGUF` / `Qwen3.5-4B-Q4_K_M.gguf` | 2,740,937,888 字节 / 2.74 GB | 首先验证本地链路和样片质量；给 8GB 卡留出比 9B 更大的上下文/运行余量 |
| 首轮较大模型 | `unsloth/Qwen3.5-9B-GGUF` / `Qwen3.5-9B-Q4_K_M.gguf` | 5,680,522,464 字节 / 5.68 GB | 与 4B 对比内容理解与原话可靠性；需要实测 GPU 卸载、上下文及 CPU 分担，不能保证全 GPU 运行 |
| 4B 的量化对照 | `unsloth/Qwen3.5-4B-GGUF` / `Qwen3.5-4B-Q5_K_M.gguf` | 3,143,656,608 字节 / 3.14 GB | 若 4B 运行资源更合适，再测试较高精度是否带来收益；并不保证因此胜过 9B |
| 兼容性/非思考备选 | `unsloth/Qwen3-4B-Instruct-2507-GGUF` / `Qwen3-4B-Instruct-2507-Q4_K_M.gguf` | 2,497,281,120 字节 / 2.50 GB | 官方说明该版本仅非思考输出，有助于控制格式和等待；不是已实测更好的直播模型 |

首轮两份 Q4 文件合计约 **8.42 GB**。不需要把一个 GGUF 仓库中的全部量化、BF16、imatrix 与视觉组件一起下载。4B/9B 都是待比较的候选，不提前确定最终模型。

官方与量化来源：

- [Qwen3.5-4B 模型卡](https://huggingface.co/Qwen/Qwen3.5-4B)、[4B GGUF 文件列表](https://huggingface.co/unsloth/Qwen3.5-4B-GGUF/tree/main)。
- [Qwen3.5-9B 模型卡](https://huggingface.co/Qwen/Qwen3.5-9B)、[9B GGUF 文件列表](https://huggingface.co/unsloth/Qwen3.5-9B-GGUF/tree/main)。
- [Qwen3-4B-Instruct-2507 模型卡](https://huggingface.co/Qwen/Qwen3-4B-Instruct-2507)、[对应 GGUF](https://huggingface.co/unsloth/Qwen3-4B-Instruct-2507-GGUF/tree/main)。

本次元数据中这些模型/量化仓库均标为 Apache-2.0。部署时固定 revision 并核对下载文件哈希，不能只保存一个会变化的 main 链接。

## 特殊量化与视觉附件

Hugging Face 的 llama.cpp 页面当前给出的示例标签是 `UD-Q4_K_XL`，不是 `Q4_K_M`：4B 对应 2.91 GB，9B 对应 5.97 GB。它们是可选对照，标签应原样保留，不与传统 Q4 文件混称。选择传统 Q4_K_M 是为延续既定对比基线、减少同时改变模型规模与量化方案的因素，不是在宣称其质量最佳。

仓库还提供 `mmproj-F16.gguf`，4B 约 672 MB，9B 约 918 MB。它是视觉相关附件；当前只分析字幕的文本流程不启用图像输入，不必为此新增视觉链路。[GGUF 多模态说明](https://github.com/ggml-org/llama.cpp/blob/master/docs/multimodal.md)

页面的 Hardware compatibility 需要登录设置硬件，本次未获取到对这张显卡的自动适配判定。以上排序是结合文件容量、任务和本机条件作出的建议，不是 Hugging Face 已认证的运行保证。

之前 Ollama 的 3.3/6.6GB 标签描述的是另一分发包；不能与本表 2.74/5.68GB 的独立 GGUF 直接混用。运行还需要上下文缓存、缓冲和桌面显存，不能按文件大小直接决定能否加载。

## 可选升级模型

| 模型 | 何时考虑 | 接入代价/当前判断 |
|---|---|---|
| `openai/whisper-large-v3-turbo` | 当前转写速度成为瓶颈时比较 | 保留现有 large-v2 作为质量基准。现有 XXL 接口使用 CTranslate2，不能直接填原始 Transformers 权重目录 |
| `dropbox-dash/faster-whisper-large-v3-turbo` | Whisper turbo 的 CTranslate2 候选 | 发布者模型卡明确由 OpenAI turbo 转换、FP16；仍需确认本机 XXL 版本兼容、词级时间戳和中文识别表现。原 `mobiuslabsgmbh` 地址现重定向到该仓库 |
| `Qwen/Qwen3-ASR-0.6B` / `Qwen/Qwen3-ASR-1.7B` | 中文、方言、专名或唱歌识别出现实际质量问题时 | 官方提供两个规模。需要独立适配到统一转写协议，不是替换一串模型名即可。配置中已有的远端 1.7B 名称不代表本机有权重 |
| `Qwen/Qwen3-ForcedAligner-0.6B` | 采用 Qwen ASR 并需要精细时间戳，或单独验证对齐改进时 | 对齐文字与音频，输出字/词时间；不是内容选择模型。现有 Whisper 已有词级时间戳路径，所以当前不是必需依赖 |
| `Qwen/Qwen3-Embedding-0.6B` | 时间重叠/文本规则仍无法可靠去重、检索相似话题时 | 生成文本向量，不能写标题理由。先证明需要，再增加；不作为修复覆盖率和输出校验的前置依赖 |

来源：[Whisper turbo 官方模型卡](https://huggingface.co/openai/whisper-large-v3-turbo)、[CTranslate2 发布者说明](https://huggingface.co/dropbox-dash/faster-whisper-large-v3-turbo)、[Qwen ASR 0.6B](https://huggingface.co/Qwen/Qwen3-ASR-0.6B)、[1.7B](https://huggingface.co/Qwen/Qwen3-ASR-1.7B)、[ForcedAligner](https://huggingface.co/Qwen/Qwen3-ForcedAligner-0.6B)、[Embedding](https://huggingface.co/Qwen/Qwen3-Embedding-0.6B)。

Qwen ASR 官方示例为返回时间戳加载 ForcedAligner；不能只看到文字成功就宣布已满足字幕/打轴时间要求。官方 BF16/vLLM/FlashAttention 示例也不能直接当作本机 2060 SUPER 的验证配置。

## 运行方案与 DSH 接入要求

- 8GB 显存，今日一次快照空闲 5416 MiB。9B Q4 主权重约 5.29 GiB，几乎没有给上下文与运行缓冲留出余量，因此不承诺按该快照可全 GPU 运行。运行时可评估 CPU/GPU 混合卸载。[llama.cpp 官方说明](https://github.com/ggml-org/llama.cpp)
- 运行时首轮只选一个。Ollama 便于模型管理，llama.cpp 便于固定 GGUF 与受管理的进程生命周期；最终取舍由小型兼容验证确定，不同时安装多套重复模型。两者都不自动解决项目的资源与请求策略缺口。[Ollama](https://ollama.com/library/qwen3.5)、[llama.cpp](https://github.com/ggml-org/llama.cpp)
- 模型 profile 至少记录：原模型、量化发布者、revision、文件哈希、精确量化名、模板/思考模式、上下文、输出上限和加载卸载方式。Qwen3.5 默认思考，按该运行时正式参数关闭/限制；不要只用删除 `<think>` 的正则替代生成控制。[官方参数示例](https://huggingface.co/Qwen/Qwen3.5-4B)
- 可从 8K 总上下文做兼容起测，但它不是验收结论；输入、指令、模板和输出必须合计预算，不能再用现有“字幕 6000 + 输出 4000”却配置 8K。需要时按资源与质量测试提高上下文。
- 先完成 [审查要求 A/B/C](../handoff/DSH-next-tasks-2026-11-03.md)：覆盖率、认证策略、资源生命周期与输出证据。随后固定同一转写对比 4B/9B，评价漏选、误选、边界、原话真实性、人工修改量和耗时。
- 不以通用榜单或参数量证明直播梗理解；本次只是资料核实，没有真实模型质量或速度结论。严格本地、失败不转云端继续生效。
