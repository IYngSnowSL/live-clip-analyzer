# live-clip-analyzer · 直播切片分析

给切片创作者的本地录播工作台。选择一段直播录像，应用生成全场字幕、标出值得剪的候选片段，并给出起止时间、评分、内容梗概、剪辑看点和字幕原话。你可以在同一个页面筛选、看片、调整切点，再导出视频或把轴清单交给剪辑同伴。

当前开发分支基于 [应用版本 0.6.4](app/__init__.py)，包含暖白金纹工作台和 [尚未发版的更新](CHANGELOG.md#未发布)。项目采用 [MIT 许可证](LICENSE)。

> 本软件代码内容全部由 AI 生成。

## 快速开始

### 1. 安装应用依赖

以 Python 3.11 或更新版本作为运行环境。安装 FFmpeg，并确认终端能找到 `ffmpeg` 和 `ffprobe`。工作台由 FastAPI 提供，浏览器可直接访问。 [FFmpeg 官方下载](https://ffmpeg.org/download.html)

获取当前分支的源码后，在 Windows PowerShell 中进入仓库根目录并执行以下命令。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
ffmpeg -version
ffprobe -version
```

在 Linux 或 macOS 上，虚拟环境的 Python 路径为 `./.venv/bin/python`。本地运行的实测记录以 Windows 为主，Windows 的独立 Whisper 程序和系统 OCR 见下文。在其他平台上，可以配置本机 OpenAI 兼容的 ASR 服务。

### 2. 准备两个本机引擎

#### 本地 ASR 引擎

**语音转写（ASR）**负责生成带时间戳的全场字幕。Windows 默认调用独立的 Faster-Whisper-XXL，需要本机程序和匹配的 CTranslate2 模型目录。已有卡卡字幕助手的用户可以复用其中的转写程序和模型。安装位置因机器而异，请按实际路径填写。 [Faster-Whisper-XXL](https://github.com/Purfview/whisper-standalone-win) · [VideoCaptioner](https://github.com/WEIFENG2333/VideoCaptioner)

#### 本地文本模型

**文本模型（LLM）**读取字幕并找出候选。可用 llama.cpp 或 Ollama 的本机 OpenAI 兼容服务。选用 llama.cpp 时，可在一个独立终端运行下面的命令，替换程序和 GGUF 路径为实际位置。案例中的服务地址为 `http://127.0.0.1:8080/v1`，模型名为 `local-llm`。Ollama 的本机地址通常为 `http://127.0.0.1:11434/v1`，模型名使用服务实际列出的名称。 [llama.cpp Server 文档](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md) · [Ollama 兼容接口文档](https://docs.ollama.com/api/openai-compatibility)

```powershell
.\llama-server.exe -m "C:/Models/text-model.gguf" --host 127.0.0.1 --port 8080 --alias local-llm -c 8192
```

#### 填写本机配置

在仓库根目录新建 `config.local.yaml`。以下配置搭配外部启动的 llama.cpp 和 Windows 本地转写。

```yaml
inference:
  mode: strict_local
  runtime: external

ai:
  llm_model: local-llm
  endpoints:
    llm:
      base_url: http://127.0.0.1:8080/v1
      auth_mode: none

asr:
  engine: local
  local_whisper_bin: 'C:/Tools/Faster-Whisper-XXL/faster-whisper-xxl.exe'
  local_model_path: 'C:/Models/faster-whisper-large-v2'
  local_device: cuda
  local_compute_type: default
```

- **在 CPU 上转写**可设置 `asr.local_device: cpu` 和 `asr.local_compute_type: int8`。默认 CUDA 自动配置会按空闲显存选择精度和批处理方式。需要 CUDA 失败后用 CPU 补转时，设置 `asr.local_fallback_cpu: true`。
- **通过本机 ASR 服务转写**可设置 `asr.engine: api`，并填写 `ai.asr_model` 与 `ai.endpoints.asr.base_url`。服务须支持 `POST /v1/audio/transcriptions`。只返回全文的服务会给整块分配一个区间，字幕定位会更粗。
- 仓库也提供 [模型下载工具](tools/fetch_models.py) 和 [Windows llama.cpp 运行时下载工具](tools/fetch_runtime.py)，供准备本地模型时使用。工具里的默认目录可以按机器环境调整。

### 3. 启动并检查

```powershell
.\.venv\Scripts\python.exe run.py
```

打开 [本机工作台](http://127.0.0.1:8000/)。在右上角打开「设置」，对「文本模型」测试连接，并用「运行诊断」检查推理边界、FFmpeg、Whisper 路径和 GPU 状态。优先试一小段对话清楚、含已知看点的录播。

工作台的设置会写到 `config.local.yaml`。实际配置按**内置默认值 → `config.yaml` → `config.local.yaml` → `LCA_*` 环境变量**覆盖。文本模型和转写模型的专用接口地址优先于全局地址。若设置看起来已经保存但诊断显示了其他地址，检查 `LCA_LLM_BASE_URL`、`LCA_BASE_URL` 和文本模型专用配置。 [完整配置](config.yaml) · [环境变量映射](app/config.py)

## 使用工作台

1. **导入录播。** 选择 MP4、FLV、MKV、MOV 等本机视频，单次最多提交 20 个。弹幕 XML 可手动指定，留空时会查找视频旁的同名 XML。弹幕时间偏移以秒为单位，用于对齐录播画面。源视频需要有音轨。
2. **筛选候选。** 「切片候选」支持按类型、复核状态、时长和最低评分过滤，也可以按时间、评分或时长排序。搜索会匹配标题、内容说明、关键词、字幕原话和已经识别的画面文字。「全场字幕」可以搜索并跳转到对应时间。
3. **预览和复核。** 点击候选时间或「预览片段」打开内嵌播放器。每条轴分开呈现梗概、剪辑看点、建议、字幕原话和可用的弹幕峰值。用「复核打轴」修改起止时间与标题。评分和说明由文本模型生成，字幕原话可以回到源视频核对。
4. **识别画面文字。** 在 Windows 上点击候选里的「识别画面文字」。应用用系统 OCR 对当前轴内少量画面采样，去重后缓存结果。可点击识别时间跳转，改动起止时间后可重新识别。OCR 需要系统已安装识别语言，有简体中文语言包时优先使用。短暂闪过的文字可能落在取样点之间。
5. **分享或导出。** 工作台提供包含梗概、看点、类型和关键词的 CSV 与可粘贴到表格的轴清单。导出视频时，快切直接复制音视频流，起点可能受关键帧影响。精切重编码为 H.264/AAC，起止更准确。导出使用已保存的复核值。

已有任务可以用以下方式继续处理。

- **恢复**用于失败或部分完成的任务。程序校验素材与配置，复用有效缓存。本地 Whisper 可补跑缺失的转写块，文本模型会复用分析账本中成功的块。
- **重新打轴**复用已有转写，按当前分析配置重建轴。可调整目标时长，或启用精细模式缩短分析窗口。新结果会替换旧轴及其人工复核值。需要保留旧结果时，可以先导出轴清单。
- **重建字幕**可调用字幕重建 API，使用已有转写缓存重新写出 SRT。

## 数据如何处理

```mermaid
flowchart TD
    A["本地录播"] --> B["FFmpeg 分块与时间清单"]
    B --> C["ASR 全场转写"]
    C --> D["SRT 字幕"]
    C --> E["文本模型按字幕句子 ID 找候选"]
    E --> F["校验原话 · 合并同一事件 · 静音精修"]
    F --> G["切片报告与人工复核"]
    I["可选弹幕 XML"] -.-> G
    G --> J["Windows 按需识别画面文字"]
    G --> H["CSV · 共享表格 · MP4"]
```

录播按源媒体时间分块，默认每块 30 分钟。本地 Whisper 使用 16 kHz 单声道 PCM，缓存约 **115 MB/小时**。ASR 接口模式使用 MP3。预览视频由独立队列准备，转写可先开始。文本分析默认每 10 分钟一窗、相邻窗重叠 1 分钟，超过 token 预算时继续拆分。模型按句子 ID 提议切点，程序回填真实字幕原话，再按事件、长度和静音调整边界。

弹幕分析在候选生成后添加轴内峰值；画面 OCR 是复核阶段按需执行。完成状态与识别覆盖率会在报告页展示。一个窗口可以成功分析且没有合适候选。只完成部分块时，可查看报告里的未覆盖区间和诊断信息。

| 产物 | 默认位置 |
| --- | --- |
| SQLite 任务与切片轴 | `data/app.db` |
| 音频分块和时间清单 | `data/tasks/<任务 ID>/audio/chunks/` |
| 转写与文本分析缓存 | `data/tasks/<任务 ID>/asr.json`、`llm_blocks.json` 等 |
| 预览视频与切片成品 | `data/tasks/<任务 ID>/converted/`、`exports/` |
| 全场 SRT 字幕 | 原视频旁的 `[生成日期]_视频名/视频名.srt` |

## 本地推理与诊断

默认的 `strict_local` 模式仅允许本机回环地址，推理 HTTP 请求忽略系统代理并拒绝重定向。失败后由本机报告错误。无认证的本机服务可以使用 `auth_mode: none`。工作台默认绑定 `127.0.0.1`，接口没有登录鉴权，部署时请保留回环绑定。

GPU 阶段协调器默认让转写和文本推理跨任务串行，适合两种模型共用一张显卡。默认 `inference.runtime: external` 由用户启动文本服务。需要应用管理模型驻留时，已有 `ollama` 和 `managed` 运行方式，配置字段见 [运行时实现](app/services/local_runtime.py) 和 [架构决策](docs/adr/0008-strict-local-inference-implementation.md)。

- **文本端点被拒绝**时，检查最终生效的 LLM 专用地址并改为本机回环，再运行连接诊断。
- **有字幕但没有候选**时，先查看任务状态与覆盖率。分析可能成功但没有满足条件的片段，也可能因模型不可达、输出无效或分块失败停在分析阶段。
- **视频暂时播不了**时，检查预览是否还在生成。需要转换的源视频要等后台转封装或重编码完成。
- **本机配置和处理产物**保留在仓库忽略的 `config.local.yaml`、`data/` 等位置。字幕写在原视频旁，可单独用于剪辑。

服务启动后可访问 [交互式 API 文档](http://127.0.0.1:8000/docs)。常用接口为：

- `GET /api/status` 查看推理边界、工具链与 GPU 阶段。
- `POST /api/status/probe?kind=llm` 探测已运行的文本模型能否生成并返回可解析 JSON。
- `POST /api/tasks/{task_id}/axles/{axle_id}/ocr` 识别一条轴的画面文字。
- `POST /api/tasks/{task_id}/subtitle/rebuild` 从已有转写重建 SRT。
- `GET /api/tasks/{task_id}/axles.csv?editorial=true` 下载含说明字段的轴清单。

## 开发与验证

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -t . -v
```

前端逻辑回归使用 Node.js，真实媒体用例需要 FFmpeg。模型相关自动化回归使用隔离的本机模拟服务。**当前 Windows 分支的 138 项自动化回归已通过**。

真机已用合成高光跑通 GPU Whisper、llama.cpp 4B、Windows 中文 OCR 和 MP4 导出，并用 Edge 验证过筛选、内嵌预览、OCR 搜索、复核保存和窄屏布局。一段 65 秒的真实录播转写出 17 句，文本分析复测返回 0 条候选。真实长录播总耗时、候选召回率和 4B 与 9B 的质量差异仍待评估。

一段 8 分钟合成 FLV 的音频准备基准中，旧两步 MP3 方案和当前单步 PCM 方案的三次运行中位数分别为 1.45 秒和 0.66 秒。计时覆盖音频准备阶段。

- [版本记录](CHANGELOG.md)
- [术语表](CONTEXT.md)
- [架构决策](docs/adr/)
- [历史交接与验收证据](docs/handoff/)
