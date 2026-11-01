# 本机模型盘点：权重、位置与复用判断

扫描日期：2026-10-30，2026-10-31 已重新全盘复核；下表以 31 日为准。扫描是只读操作，未加载模型、未运行推理、未安装下载或删除任何模型。

> 路径更新：31 日确认 Whisper small 与配套 Silero 的新位置为 `D:\DeepSeekHarness\dsh-home` 下对应目录；旧 HermesAgent 路径已不存在。下表已使用新路径。原路径与新路径的同名权重 SHA-256 一致，本轮没有移动或删除文件。

## 结论

本机不仅有 Whisper，还存在 ComfyUI 绘图模型、Qwen 文本编码器、人声分离/降噪、抠图、语音活动检测，以及大量软件附带的专用模型。但**没有发现已部署、可供本项目直接调用的通用本地聊天服务**。配置中的 DeepSeek 文本模型是云端名称，不能算本地模型。

最适合直接保留的资源是项目正在配置使用的 faster-whisper-large-v2。两份额外 Whisper small 可作备选，但格式不同；ComfyUI 的 Qwen 编码器不能直接当作已经部署好的 Instruct 模型。

## 扫描范围与限制

对 C、D、E、G 四个固定盘递归枚举文件名与大小，覆盖隐藏目录、应用目录和常用模型缓存；按多种权重扩展名、模型文件名、缓存 blobs 及具名模型 ZIP 筛选。没有读取聊天记录、凭据、录播内容；只读取必要的配置白名单字段、safetensors JSON 头及 ZIP 目录索引。

<!-- COVERAGE -->

| 磁盘 | 枚举文件数 | 枚举目录数 | 模型候选文件 | 读取失败记录 | 跳过目录重解析点 |
|---|---:|---:|---:|---:|---:|
| C:\ | 862687 | 196456 | 403 | 116 | 168 |
| D:\ | 1065859 | 117241 | 928 | 2 | 868 |
| E:\ | 20346 | 733 | 1 | 1 | 0 |
| G:\ | 16111 | 994 | 79 | 1 | 0 |

最终枚举 1,965,003 个文件，筛出 1,411 个候选。统计以扩展扫描为准，不把第一轮与补充轮相加。

<!-- END_COVERAGE -->

**候选数不是模型数量。** `.pth` 也可能是 Python 路径文件，`.pb` 可能是浏览器数据，`.bin` 可能是游戏资源，`.model` 也可能是 tokenizer 或私有格式。完整候选与分类保存在 CSV/JSON 中，不能直接把总数当成 AI 模型总数。

未遍历目录重解析点以避免循环；模型相关映射已另核对。访问失败的目录与所有跳过的重解析点保留在原始 JSON，未更改权限。未挂载虚拟机/WSL/容器磁盘，未拆解任意安装包、加密文件或 DLL 内嵌模型，不能保证识别任意扩展名的私有权重。因此这是**可访问文件系统范围的完整枚举与模型候选核查**，不是数学意义上证明整机没有其他模型。

## 与本项目最相关的模型

| 模型/组件 | 实际位置 | 判断 |
|---|---|---|
| faster-whisper-large-v2 | `D:\AdobE\VideoCaptioner\AppData\models\faster-whisper-large-v2\model.bin` | 3,086,912,962 字节，约 2.875 GiB；配套 config/tokenizer/vocabulary 存在，当前项目指向它 |
| Whisper small / GGML，第一份 | `D:\DeepSeekHarness\dsh-home\bili-sum\tools\models\ggml-small.bin` | 487,601,967 字节；供 whisper.cpp 使用 |
| Whisper small / GGML，第二份 | `D:\DeepSeekHarness\dsh-home\profiles\desktop\node_modules\dsh-bili-sum\tools\models\ggml-small.bin` | 与第一份 SHA-256 一致；未删除、未合并 |
| Silero v6.2.0 / GGML | 上述两处 `tools\models\ggml-silero-v6.2.0.bin` | 各 885,098 字节，两份哈希一致；语音检测辅助 |
| Kim_Vocal_2、UVR-MDX-NET-Inst_HQ_3 | `D:\AI-TooLbox\Vocal-BGM-Filter\Ultimate Vocal Remover\models\MDX_Net_Models` | 两个 ONNX 文件，各 66,759,214 字节；人声/伴奏分离候选 |
| 1_HP-UVR、UVR-DeNoise-Lite | 同一 UVR 目录的 `models\VR_Models` | 分别 126,792,647 与 17,922,277 字节；分离/降噪资源 |
| Silero / pyannote VAD / WeSpeaker | `D:\AdobE\VideoCaptioner\resource\bin\Faster-Whisper-XXL\_xxl_data\faster_whisper\assets` | 多版本语音检测、说话人组件及 Kim_Vocal_2；随软件存在不代表当前命令启用全部功能 |
| Silero VAD v6 | `D:\GitRepository\BiliLiveCut\.venv\Lib\site-packages\faster_whisper\assets` 等 | Python 环境附带，小模型不等于完整 Whisper ASR 权重 |

精确到每个文件的路径和大小见后面的核心资源表以及 [分类 CSV](recheck-2026-10-31/local-model-classified.csv)。两份 small 与 Silero 的重复判断有 [哈希证据](recheck-2026-10-31/duplicate-weight-hashes.json)，其他同名文件未一律认定内容相同。

## G 盘 ComfyUI 资源

实际存储根目录：`G:\AI\ComfyUI\models`。`D:\GitRepository\AGitDL\ComfyUI\models` 是指向这里的目录映射，不能重复计算两份占用。

| 文件（相对于实际根目录） | 大小约 GiB | 用途判断 |
|---|---:|---|
| `diffusion_models\anima-aesthetic-v1.1.safetensors` | 3.895 | Anima 图像生成权重 |
| `diffusion_models\anima-base-v1.0.safetensors` | 3.895 | Anima 基础图像生成权重 |
| `diffusion_models\flux-2-klein-4b.safetensors` | 7.219 | FLUX 图像生成权重，文件名带 4b 不代表聊天模型 |
| `loras\anima-turbo-lora-v0.2.safetensors` | 0.139 | LoRA，需配套基础模型 |
| `text_encoders\qwen_3_06b_base.safetensors` | 1.110 | 绘图流程的 Qwen3 编码器资源 |
| `text_encoders\qwen_3_4b.safetensors` | 7.493 | 绘图流程的 Qwen3 编码器资源 |
| `vae\flux2-vae.safetensors` | 0.313 | 图像编码/解码组件 |
| `vae\qwen_image_vae.safetensors` | 0.236 | 图像编码/解码组件 |

这 8 个权重文件约 24.30 GiB。通过只读 safetensors 头确认结构：两个 Qwen 文件有 `model.embed_tokens` 与 transformer 层，类型为 BF16，未见独立 `lm_head` 键；同目录未见独立聊天模型配套配置/tokenizer。**没有 lm_head 本身不能证明模型无法生成**（可能共享嵌入权重），但现有证据不足以确认来源、指令微调、聊天模板和完整生成配置。它们也不是已规划的 Qwen3.5-4B/9B 量化包。交接时应按“已有绘图组件，聊天复用未验证”记录，不直接改造这些原文件。[头部核查](safetensors-headers.json)

## 其他实际存在的模型与专用资源

- **抠图**：`C:\Users\pc\.rembg\models\bria-rmbg\bria-rmbg.onnx`，1,024,331,469 字节；`C:\Users\pc\.u2net\u2net.onnx`，175,997,641 字节。可供未来封面处理研究，不替代 ASR/LLM。
- **IDE 本地补全**：`C:\Users\pc\AppData\Local\JetBrains\IntelliJIdea2025.3\full-line\models\0905e9b0-0606-368a-b34d-122e77024c3a\flcc.model`，68,636,608 字节；安装目录 `D:\JetBrains\IntelliJIdea2025.3\plugins\fullLine` 另有 Java/Kotlin 模型 ZIP，索引中各包含同等大小的 `flcc.model`。专用补全模型，不能据此宣称本地聊天服务已就绪。
- **剪映、飞书、钉钉、QQ 等**：有 `.model`、`.mnn` 与 NCNN 模型候选，涉及抠像、OCR、降噪、图像特效、声音处理；用途主要按目录/文件名推断，未验证私有格式或开放复用权限。
- **MAA / MaaEnd**：`D:\MAA-win-x64-v6.10.7\resource`、`D:\MaaEnd-win-x86_64-v1.17.2\resource\model` 中存在 OCR、检测、方向和地图等 ONNX 模型。面向游戏界面，不作为通用视频理解能力。
- **VTube Studio**：`D:\SteamLibrary\steamapps\common\VTube Studio\VTube Studio_Data\StreamingAssets\OpenSeeFaceTracker_v_1_20_2` 中有面部、注视、手掌/手部相关 ONNX/TFLite 资源。
- **Adobe Photoshop**：`D:\AdobE\Adobe Photoshop 2023\Required\Sensei_Models\Deep_Font`、`Required\Upscale` 有字体和放大资源候选；Premiere/Media Encoder 的 `DVAMLTestAssets` 是极小测试图，不能当成生产 AI 模型。
- **软件附带小模型**：B 站直播姬 VQA、Discord 分割、WPS 图像分类、浏览器视觉/安全模型、Windows 更新预测、Hermes 唤醒词等。完整路径已在分类清单中，不把它们算作可直接替换云端打轴的模型。
- **OOPZ**：两个 `liteav_ains_model_files.zip` 的目录索引包含 `tap_ains_model.liteavbin`，未解压或运行。

## 运行环境与项目配置

扫描找到 Faster-Whisper-XXL，以及随两个 dsh-bili-sum 目录附带的 whisper-cli/whisper-server。没有找到目标运行时文件名对应的 Ollama、llama-server、LM Studio、GPT4All、Jan 可执行文件；PATH 检查也未找到 Ollama/llama-server/lms。此为已列范围内的发现，不排除改名程序或未挂载镜像。

安全白名单中的 `OLLAMA_MODELS`、`HF_HOME`、`HF_HUB_CACHE`、`TRANSFORMERS_CACHE`、`TORCH_HOME`、`MODELSCOPE_CACHE` 等在本轮检查进程未设置；没有读取其他常驻进程的环境。

项目读取到的配置：ASR=local、device=cuda、compute=default、batched=true、CPU fallback=false；LLM=`deepseek-ai/DeepSeek-V4-Flash`；远端 ASR 备用=`Qwen/Qwen3-ASR-1.7B`；视觉预留=`deepseek-ai/DeepSeek-OCR`。独立 LLM 地址未配置，仍继承云端全局地址。**当前项目尚未切换严格本地。** 本清单不记录任何 API key 或片段。[脱敏运行快照](runtime-snapshot.json)

## 完整核心资源文件表

只包含明确关联 ASR、音频辅助、绘图、抠图的主要文件，不把软件测试数据混入。文件级“存在”不等于成功加载或质量合格。

<!-- CORE_FILES -->

| 实际文件路径 | 字节数 | GiB |
|---|---:|---:|
| `C:\Users\pc\.rembg\models\bria-rmbg\bria-rmbg.onnx` | 1,024,331,469 | 0.9540 |
| `C:\Users\pc\.u2net\u2net.onnx` | 175,997,641 | 0.1639 |
| `D:\AdobE\VideoCaptioner\AppData\models\faster-whisper-large-v2\model.bin` | 3,086,912,962 | 2.8749 |
| `D:\AdobE\VideoCaptioner\resource\bin\Faster-Whisper-XXL\_xxl_data\faster_whisper\assets\Kim_Vocal_2.onnx` | 66,759,214 | 0.0622 |
| `D:\AdobE\VideoCaptioner\resource\bin\Faster-Whisper-XXL\_xxl_data\faster_whisper\assets\pyannote_vad_v3.bin` | 5,905,440 | 0.0055 |
| `D:\AdobE\VideoCaptioner\resource\bin\Faster-Whisper-XXL\_xxl_data\faster_whisper\assets\pyannote_vad_v3.onnx` | 5,983,655 | 0.0056 |
| `D:\AdobE\VideoCaptioner\resource\bin\Faster-Whisper-XXL\_xxl_data\faster_whisper\assets\pyannote_wespeaker-voxceleb-resnet34-LM.bin` | 26,645,418 | 0.0248 |
| `D:\AdobE\VideoCaptioner\resource\bin\Faster-Whisper-XXL\_xxl_data\faster_whisper\assets\silero_decoder_v5.onnx` | 532,505 | 0.0005 |
| `D:\AdobE\VideoCaptioner\resource\bin\Faster-Whisper-XXL\_xxl_data\faster_whisper\assets\silero_encoder_v5.onnx` | 713,415 | 0.0007 |
| `D:\AdobE\VideoCaptioner\resource\bin\Faster-Whisper-XXL\_xxl_data\faster_whisper\assets\silero_vad.onnx` | 1,807,524 | 0.0017 |
| `D:\AdobE\VideoCaptioner\resource\bin\Faster-Whisper-XXL\_xxl_data\faster_whisper\assets\wespeaker_voxceleb_resnet34_LM.onnx` | 26,530,309 | 0.0247 |
| `D:\AdobE\VideoCaptioner\resource\bin\Faster-Whisper-XXL\_xxl_data\faster_whisper\assets\silero_v3\files\silero_vad.onnx` | 797,513 | 0.0007 |
| `D:\AdobE\VideoCaptioner\resource\bin\Faster-Whisper-XXL\_xxl_data\faster_whisper\assets\silero_v4\files\silero_vad.onnx` | 1,807,522 | 0.0017 |
| `D:\AdobE\VideoCaptioner\resource\bin\Faster-Whisper-XXL\_xxl_data\faster_whisper\assets\silero_v5\files\silero_vad.onnx` | 2,327,524 | 0.0022 |
| `D:\AI-TooLbox\Vocal-BGM-Filter\Ultimate Vocal Remover\models\MDX_Net_Models\Kim_Vocal_2.onnx` | 66,759,214 | 0.0622 |
| `D:\AI-TooLbox\Vocal-BGM-Filter\Ultimate Vocal Remover\models\MDX_Net_Models\UVR-MDX-NET-Inst_HQ_3.onnx` | 66,759,214 | 0.0622 |
| `D:\AI-TooLbox\Vocal-BGM-Filter\Ultimate Vocal Remover\models\VR_Models\1_HP-UVR.pth` | 126,792,647 | 0.1181 |
| `D:\AI-TooLbox\Vocal-BGM-Filter\Ultimate Vocal Remover\models\VR_Models\UVR-DeNoise-Lite.pth` | 17,922,277 | 0.0167 |
| `D:\DeepSeekHarness\dsh-home\bili-sum\tools\models\ggml-silero-v6.2.0.bin` | 885,098 | 0.0008 |
| `D:\DeepSeekHarness\dsh-home\bili-sum\tools\models\ggml-small.bin` | 487,601,967 | 0.4541 |
| `D:\DeepSeekHarness\dsh-home\profiles\desktop\node_modules\dsh-bili-sum\tools\models\ggml-silero-v6.2.0.bin` | 885,098 | 0.0008 |
| `D:\DeepSeekHarness\dsh-home\profiles\desktop\node_modules\dsh-bili-sum\tools\models\ggml-small.bin` | 487,601,967 | 0.4541 |
| `D:\GitRepository\BiliLiveCut\.venv\Lib\site-packages\faster_whisper\assets\silero_vad_v6.onnx` | 1,245,151 | 0.0012 |
| `D:\HermesAgent\Hermes Agent CN Desktop\data\versions\0.21.0-cn.18\_internal\faster_whisper\assets\silero_vad_v6.onnx` | 1,245,151 | 0.0012 |
| `D:\ZLKY-AllINone\AnaCondaPack\Lib\site-packages\faster_whisper\assets\silero_vad_v6.onnx` | 1,245,151 | 0.0012 |
| `G:\AI\ComfyUI\models\diffusion_models\anima-aesthetic-v1.1.safetensors` | 4,182,230,656 | 3.8950 |
| `G:\AI\ComfyUI\models\diffusion_models\anima-base-v1.0.safetensors` | 4,182,218,328 | 3.8950 |
| `G:\AI\ComfyUI\models\diffusion_models\flux-2-klein-4b.safetensors` | 7,751,105,712 | 7.2188 |
| `G:\AI\ComfyUI\models\loras\anima-turbo-lora-v0.2.safetensors` | 148,902,616 | 0.1387 |
| `G:\AI\ComfyUI\models\text_encoders\qwen_3_06b_base.safetensors` | 1,192,135,096 | 1.1103 |
| `G:\AI\ComfyUI\models\text_encoders\qwen_3_4b.safetensors` | 8,044,982,048 | 7.4925 |
| `G:\AI\ComfyUI\models\vae\flux2-vae.safetensors` | 336,211,292 | 0.3131 |
| `G:\AI\ComfyUI\models\vae\qwen_image_vae.safetensors` | 253,806,246 | 0.2364 |

<!-- END_CORE_FILES -->

## 软件附带模型候选的目录索引

按目录汇总，具体文件见分类 CSV。这里保留“候选”标识：没有逆向私有格式、推断许可证或测试可复用性。

<!-- APP_GROUPS -->

| 目录族（详见 CSV） | 候选文件数 | 合计 MiB |
|---|---:|---:|
| `C:\Program Files (x86)\SogouInput` | 7 | 362.44 |
| `C:\Users\pc\AppData\LocalLow\SogouPY.users\00000001` | 2 | 3.53 |
| `C:\Users\pc\AppData\Local\Discord\app-1.0.9166` | 2 | 0.48 |
| `C:\Users\pc\AppData\Local\Feishu\app` | 22 | 17.80 |
| `C:\Users\pc\AppData\Local\JetBrains\IntelliJIdea2025.3` | 1 | 65.46 |
| `C:\Users\pc\AppData\Local\JianyingPro\User Data` | 39 | 117.50 |
| `C:\Users\pc\AppData\Local\Microsoft\Edge` | 1 | 168.59 |
| `C:\Users\pc\AppData\Local\Quark\User Data` | 2 | 3.15 |
| `C:\Users\pc\AppData\Local\bililive\User Data` | 1 | 22.23 |
| `C:\Users\pc\AppData\Roaming\Tencent\xwechat` | 1 | 0.44 |
| `C:\Users\pc\AppData\Roaming\kingsoft\wps_international` | 3 | 9.04 |
| `C:\Users\pc\AppData\Roaming\liteav\oopz` | 8 | 1.64 |
| `C:\Windows\WinSxS` | 4 | 4.25 |
| `D:\AdobE\Adobe After Effects 2023` | 1 | 7.60 |
| `D:\AdobE\Adobe Photoshop 2023` | 8 | 89.78 |
| `D:\CloudMusic\resource` | 1 | 0.08 |
| `D:\Delta Force\Delta Force` | 1 | 2.21 |
| `D:\DingDing\main` | 38 | 50.29 |
| `D:\GitRepository\AGitDL` | 2 | 1.04 |
| `D:\HermesAgent\Hermes Agent CN Desktop` | 2 | 0.39 |
| `D:\KOOK\app-0.109.5` | 4 | 5.83 |
| `D:\MAA-win-x64-v6.10.7\resource` | 12 | 104.36 |
| `D:\MaaEnd-win-x86_64-v1.17.2\resource` | 6 | 98.31 |
| `D:\QQSave_message\Tencent Files` | 6 | 17.80 |
| `D:\QQcache\入门级：剪映5.9专业版（此版本所有功能都可使用）` | 66 | 151.06 |
| `D:\Qingfeng\HeyboxChat` | 7 | 3.15 |
| `D:\SteamLibrary\steamapps` | 18 | 97.01 |
| `D:\TXHY\WeMeet` | 10 | 11.00 |
| `D:\livehime\7.64.0.10819` | 16 | 11.79 |
| `D:\剪映\Jianying_Pro` | 67 | 152.92 |
| `G:\BlizzardGames\Overwatch` | 4 | 2.60 |
| `G:\视频文件夹\电脑剪映专业版 v7.2.2 解锁激活版` | 67 | 152.92 |

<!-- END_APP_GROUPS -->

## 复查依据

- [原始扫描 JSON](recheck-2026-10-31/local-model-scan.json)：磁盘、计数、访问失败、重解析点、候选文件、运行时与标记文件。
- [原始文件 CSV](recheck-2026-10-31/local-model-files.csv)、[分类 CSV](recheck-2026-10-31/local-model-classified.csv)、[分类 JSON](recheck-2026-10-31/local-model-classified.json)。
- [ZIP 索引](recheck-2026-10-31/archive-indexes.json)、[safetensors 头](safetensors-headers.json)、[重复权重哈希](recheck-2026-10-31/duplicate-weight-hashes.json)。
- [扫描脚本](inventory_models.py)、[分类脚本](classify_inventory.py)、[运行快照脚本](inspect_runtime.py)。这些是研究辅助脚本，未接入应用。

模型名称、版本来源和许可证不能只从文件名完全确定。对于私有软件附带模型，优先在原软件内使用；本项目需要额外模型时，从可追溯的正式来源独立准备，避免破坏原软件安装。


## 2026-10-31 补扫结论

四盘重新枚举 1,965,003 个文件、315,424 个目录，筛出 1,411 个候选；120 条访问失败，重解析点不递归。重新找到两份 small 和配套 Silero，新旧权重哈希相同。未发现通用聊天 GGUF 或 Ollama/llama-server/LM Studio 部署。主目录保留 30 日快照，当前全量数据在 [31 日补扫目录](recheck-2026-10-31/local-model-scan.json)，[差异记录](recheck-2026-10-31/changes.json) 说明新增和消失的路径。
