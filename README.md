# 🎬 live-clip-analyzer · 直播切片自动打轴工具

> **📢 郑重声明**
> 本软件代码内容全部由 AI 生成。

> v0.6.0 ｜ 默认严格本地推理 ｜ Windows / Linux / macOS ｜ [MIT License](LICENSE)

---

## 这是什么？

一款**本地直播录像自动打轴工具**：输入录播视频，AI 自动分析字幕，找出所有值得切的内容点，
输出每个可切片片段的**精确起止时间、标题、推荐理由与评分**——把"反复拖进度条找片段"的活交给 AI，
切片生产者只需挑选、微调、导出。

```
录播视频（FLV / MP4）
    │
    ├─① 音频分块（保存源媒体坐标清单 audio_manifest.json）
    │
    ├─② ASR 全量语音转写 ────────────► 📝 SRT 字幕文件（存视频同目录 [日期]_视频名 文件夹）
    │
    ├─③ LLM 按句 ID 找内容点并初步打轴（受 token 预算与输出校验约束）
    │
    ├─④ 内容点合并 + 长度约束（目标时长软约束 / 硬上限硬约束）
    │
    ├─⑤ 静音点精修（ffmpeg silencedetect，边界干净不留杂音）
    │
    ▼
   ✂️ 切片轴清单：精确起止 + 标题 + 理由（带时间戳举例）+ 评分 + 覆盖率
    │
    ├─ 人工复核微调 ──► 🎬 导出切片（快切 / 精切）
    └─ 📄 CSV 导出 ──► 对照剪辑软件打轴
```

## ⚠️ 当前状态（如实说明，请先读）

本版本同时做了两件事：**严格本地推理边界** + **2026-11-03 审查提出的 9 项缺陷修复**。

- ✅ 推理边界：ASR 与内容分析只允许本机回环地址（`127.0.0.1` / `localhost` / `::1`），
  **失败也不回退云端**；本地无认证时明确不发送 `Authorization`。
- ✅ 审查 F01–F09 已修复并有回归：覆盖率协议统一、块结果分类、块内句 ID 与结构化原话证据、
  策略 fail-closed、运行时生命周期、处理身份与块账本、按选定模型探测、
  重打合并校验与长度口径、导出临时文件隔离。自动化回归 **109 项**（含 3 项真实媒体 L3）。
- ✅ **真机验证（2026-11-03）**：真实 GPU Whisper + 真实 FFmpeg + 模拟 LLM，跑通
  "合成视频 → 转写 6 句 → SRT → 打轴 → 快切导出（59,518 字节）"，覆盖率 100%；
  证据在 [docs/handoff/evidence/2026-11-03/](docs/handoff/evidence/2026-11-03/)。
- ❌ **仍未完成**：本机没有本地文本模型运行时（Ollama / llama.cpp 均未安装；
  `huggingface.co` 当前不可达，权重下载不了）。所以"4B 还是 9B、真实素材质量如何"
  **没有任何实测结论**；真实浏览器验收与长录播压测也没做。

也就是说：**能保证"不会偷偷上云"，也能用真实转写跑通全链路，但还不能保证"本地模型够好用"**。
后者需要接入本地模型后，用真实样片做比较（方法见 `docs/handoff/`）。

## ✨ 功能特性

| 功能 | 说明 |
|---|---|
| **自动打轴** | 唯一核心功能：AI 从字幕中找出名场面/趣点/高光/爆点，给出精确起止时间与内容说明 |
| **严格本地推理** | 只允许本机回环目标；禁止重定向、忽略系统代理、失败不回退云端 |
| **本地无认证** | 本地服务默认**不发送 Authorization**，不会把云端密钥带给本机服务 |
| **全局 GPU 串行** | Whisper 与文本模型跨任务分阶段独占显卡，避免 8GB 显存互相挤爆 |
| **覆盖率与部分完成** | 转写/分析哪块失败、哪段时间没覆盖，页面直接显示，不伪装"完成" |
| **SRT 字幕文件** | ASR 完成后自动生成：无表情、句读+情感标点（无句号），可直接插入剪辑软件 |
| **批量处理** | 文件浏览器多选视频，一次创建多个任务；整批先校验再入库，失败不留半批任务 |
| **重新打轴** | 复用转写结果（不再跑 ASR），可改目标时长；同一任务单飞，重复点击不会叠加执行 |
| **人工复核** | 微调每个轴的起止时间与标题，导出以复核值为准；区间与视频时长强校验 |
| **CSV / TSV 导出** | 轴清单导出；「复制全部」粘贴进 Excel / 共享表格自动成表（单元格已净化） |
| **切片导出** | 无损快切（`-c copy`）或重编码精切；每次导出独立 job，并发不覆盖 |
| **弹幕高峰标注** | 关联弹幕后每个轴标注**轴内**弹幕密度峰值时刻（🔥 可点击跳转视频） |
| **本地环境诊断** | 设置页一键诊断：推理边界、模型服务生成探测、ffmpeg/whisper 路径、显存 |

## 🚀 新手教程（零基础）

> 适合第一次接触这类软件的 Windows 用户。

### 第 1 步：安装 Python

1. 打开 <https://www.python.org/downloads/>，点黄色「Download Python」按钮下载
2. 双击安装包，**务必勾选最底部的 `Add python.exe to PATH`**，然后一路 Install Now

### 第 2 步：获取本软件

从仓库解压到任意文件夹（如 `D:\live-clip-analyzer`）。

### 第 3 步：安装依赖

打开解压出来的文件夹，在地址栏输入 `cmd` 回车，然后：

```bat
pip install -r requirements.txt
```

### 第 4 步：安装 FFmpeg

- **方法一（推荐，Win10/11）**：`winget install ffmpeg`，装完后**重开黑窗口**
- **方法二**：去 <https://ffmpeg.org/download.html> 下载 Windows 版，把 `bin` 加入系统 PATH

### 第 5 步：接入本地模型（打轴必需，且必须在本机）

本版本**只接受本机回环地址**，所以需要一个跑在本机的 OpenAI 兼容服务。以 Ollama 为例：

```bat
:: 一次性准备（准备阶段允许联网下载；运行阶段离线也能跑）
winget install Ollama.Ollama
ollama pull qwen3.5:4b-q4_K_M
```

> 8GB 显存（如 RTX 2060 SUPER）建议先试 4B 的 Q4_K_M；9B 需要更多显存或 CPU 分担。
> 具体选哪个要以真实素材的比较结果为准。

### 第 6 步：启动软件

```bat
python run.py
```

浏览器打开 **http://127.0.0.1:8000**。

### 第 7 步：第一次配置（点右上角 ⚙️）

1. 「接口地址 base_url」填 `http://127.0.0.1:11434/v1`
2. 「API Key」**留空**；「认证方式 auth_mode」选 `none`（明确不发送密钥）
3. 点「**测试连接**」→ 看到 ✅ 且提示"生成探测通过"才说明本地模型真的能跑
4. 「文本模型」填 `qwen3.5:4b-q4_K_M`
5. 点「保存」

### 第 8 步：第一次打轴

1. 首页输入录播文件完整路径（点 **📂** 浏览选择，可多选批量）
2. 点「**开始打轴**」，左侧任务列表看进度
3. 任务变「完成」/「部分完成」后点它查看结果

### 常见问题（FAQ）

| 现象 | 解决 |
|---|---|
| 提示 `python 不是内部或外部命令` | 重装 Python 并勾选 `Add python.exe to PATH`，装完**重开黑窗口** |
| 启动报找不到 `ffmpeg` / `ffprobe` | 回到第 4 步安装 FFmpeg，重开黑窗口 |
| 建任务直接报"配置校验未通过" | 设置页会列出具体字段；按提示改正后保存 |
| 任务失败提示"严格本地模式禁止访问 …" | 你填的是云端地址。改成本机地址，或显式把「推理边界」改成 `allow_remote` |
| 「测试连接」显示 🚫 被推理边界拦截 | 同上：严格本地只允许回环地址 |
| 测试连接通了但打轴失败 | 用设置页「运行诊断」看模型名是否对得上、权重是否在本机 |
| 任务显示「部分完成」 | 有音频块或分窗失败，看报告里的覆盖率提示；重试只补跑缺失部分 |
| 字幕出现繁体字 | 默认自动转简体；想要词组级准确执行一次 `pip install zhconv` |
| 没有独立显卡能用吗 | 能。把 `asr.local_device` 改成 `cpu`，只是更慢 |

### 附录：启用本地转写（复用 VideoCaptioner 的引擎）

1. 下载安装卡卡字幕助手：<https://github.com/WEIFENG2333/VideoCaptioner/releases>
2. 打开卡卡字幕助手 → 设置 → Faster Whisper → 下载 **large-v2** 模型（保持默认位置，约 3GB）
3. 回到本软件设置页：ASR 引擎选「**本地 faster-whisper（CUDA 加速）**」，保存
4. 本地模型路径默认已自动填好；若安装位置不同请改成实际路径

本地转写的高级参数在 `config.yaml` 的 `asr:` 段调整，文件内有中文注释。

## 🚀 快速开始

### 环境要求

- Python 3.10+
- FFmpeg（`ffmpeg` / `ffprobe` 已加入 PATH）
- **本地** OpenAI 兼容文本模型服务（Ollama / llama.cpp server / 其他本机推理服务）
- ASR 二选一：本地 faster-whisper（免费，可 CUDA）/ 本机 OpenAI 兼容 ASR API

### 安装与运行

```bat
cd /d D:\GitRepository\live-clip-analyzer
python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
python run.py
```

### 跑回归测试

```bat
python -m unittest discover -s tests -t . -v
```

104 项用例覆盖：请求边界与认证语义、配置校验与预算核算、模型输出校验（块内句 ID / 原话证据）、
覆盖率协议（含偏移起点）、长度约束与句子对齐、时间坐标、块级账本与身份失效、运行时生命周期
（假运行时）、导出暂存与发布、弹幕峰值、复核合并、密钥不外发、Range 流式、
重新打轴单飞与取消恢复、2026-11-03 审查 F01–F09 的反向断言、
前端纯逻辑（需本机 `node`，没有则跳过并如实标注）。

真实媒体用例（本机有 ffmpeg 才跑，否则跳过并如实标注）与真机冒烟：

```bat
python -X utf8 tests/manual/real_local_e2e.py
```

## ⚙️ 关键配置

```yaml
# config.yaml（真 key 请放 config.local.yaml，勿提交）
inference:
  mode: strict_local      # strict_local 只允许本机回环；allow_remote 仅用于调试
  text_concurrency: 1     # 本地文本模型并发（8GB 单卡建议 1）
  gpu_serial: true        # Whisper 与文本模型跨任务分阶段串行
  runtime: external       # none / external / ollama / managed（模型驻留由谁管理）

ai:
  base_url: http://127.0.0.1:11434/v1   # 本机 OpenAI 兼容服务（Ollama 默认端口）
  api_key: ""             # 本地服务一般留空
  auth_mode: inherit      # inherit / none（不发送 Authorization）/ bearer（发送）
  llm_model: qwen3.5:4b-q4_K_M
  asr_model: ""           # asr.engine=api 才用
  timeout: 300
  concurrency: 2
  num_ctx: 8192           # 本地模型上下文窗口（预算核算上限）
  endpoints:              # 每个能力可单独指定地址/密钥/认证方式
    llm: {base_url: "", api_key: "", auth_mode: ""}
    vision: {base_url: "", api_key: "", auth_mode: ""}
    asr: {base_url: "", api_key: "", auth_mode: ""}

axle:
  window_seconds: 600           # 分窗大小（秒）
  overlap_seconds: 60           # 相邻窗重叠
  target_min_seconds: 30        # 目标最短（软约束）
  target_max_seconds: 900       # 目标最长（软约束：超过就拆）
  hard_max_seconds: 3600        # 硬上限（硬约束：独立生效，不会被 target_max 抬高）
  prompt_token_budget: 6000     # 单次提示词输入预算，超出按句子边界细分（不截断）
  output_reserve_tokens: 1200   # 为模型输出预留
  prompt_safety_margin: 200     # 安全余量（含在 num_ctx 核算里）
  min_axle_seconds: 20
  merge_gap_seconds: 30
  max_axles: 100
  silence_threshold_db: -35
  silence_min_seconds: 0.4

asr:
  engine: local
  chunk_seconds: 1800
  local_model_path: D:\AdobE\VideoCaptioner\AppData\models\faster-whisper-large-v2
  local_whisper_bin: ""
  local_device: cuda            # cuda / cpu
  local_fallback_cpu: false     # 默认强制 CUDA，失败跳过该块并计入覆盖率
  local_batched: true
  local_beam_size: 5
  local_hotwords: ""
  simplified_chinese: true
  subtitle_max_chars: 30
```

**认证语义（重要）**

| auth_mode | 行为 |
|---|---|
| `none` | 明确不发送 `Authorization`，无论配了什么密钥 |
| `bearer` | 发送密钥（端点密钥优先，其次全局） |
| `inherit`（默认） | 端点有密钥就用；**严格本地 + 回环目标时不继承云端密钥**；否则用全局密钥 |

环境变量：`LCA_BASE_URL` / `LCA_API_KEY` / `LCA_AUTH_MODE` / `LCA_LLM_MODEL` /
`LCA_ASR_MODEL` / `LCA_LLM_BASE_URL` / `LCA_ASR_ENGINE` / `LCA_LOCAL_DEVICE` /
`LCA_INFERENCE_MODE` / `LCA_TEXT_CONCURRENCY` 等（完整映射见 `app/config.py` 的 `ENV_OVERRIDES`）。

## 🔌 HTTP API 一览

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/tasks` | 创建任务（先校验配置、文件类型与弹幕路径） |
| POST | `/api/tasks/batch` | 批量创建（≤20，整批先校验再事务入库） |
| GET | `/api/tasks` / `/api/tasks/{id}` | 任务列表 / 详情（含 `coverage`、`config_snapshot`、`stage`） |
| DELETE | `/api/tasks/{id}?force=true` | 删除任务；运行中需 `force=true` |
| GET | `/api/tasks/{id}/axles` | 打轴结果列表 |
| PUT | `/api/tasks/{id}/axles/{axle_id}/review` | 复核（合并已有值后校验；轴不存在返回 404） |
| POST | `/api/tasks/{id}/reaxle` | 重新打轴（单飞；并发第二个请求返回 409） |
| GET | `/api/tasks/{id}/axles.csv` | 轴清单 CSV |
| GET | `/api/tasks/{id}/subtitle` | SRT 字幕内容与路径 |
| POST | `/api/tasks/{id}/subtitle/rebuild` | 用已有 ASR 缓存重建 SRT（不调用 LLM） |
| POST | `/api/tasks/{id}/recover` | 恢复失败/部分任务：身份一致则复用转写，块账本只重算失效块 |
| GET | `/api/tasks/{id}/video` | 视频预览（Range 分块流式） |
| POST | `/api/tasks/{id}/export` | 导出切片（`axle_ids` 或 `clips`，`accurate` 显式 true/false） |
| GET | `/api/tasks/{id}/exports` | 导出结果列表（含失败项与精确小数时间） |
| GET | `/api/tasks/{id}/exports/{filename}` | 下载导出切片 |
| GET/PUT | `/api/config` | 配置读写（密钥脱敏，写入前整体校验） |
| POST | `/api/config/test-connection` | 连通测试；`deep=true` 时做真实生成 + JSON 探测 |
| GET | `/api/status` | 诊断：推理边界 / 工具链 / 显存 / GPU 阶段 / 配置错误 |
| POST | `/api/status/probe?kind=llm` | 本地模型能力探测（生成 + JSON + 模型身份 + 耗时） |
| GET | `/api/files/ls?path=…` | 本地文件浏览 |
| GET | `/api/files/drives` | 磁盘盘符列表 |
| GET | `/api/files/sibling-danmaku?video_path=…` | 查找视频同目录同名弹幕 |
| GET | `/api/files/media-info?path=…` | 读取视频时长等媒体信息 |

## 🛡️ 隐私与安全

- 密钥只存本机（`config.local.yaml` / 环境变量），不会打印、不会进 git
- **严格本地模式下不会发生任何外发请求**：非回环目标在构造客户端时就被拒绝
- 严格模式不读 `HTTP(S)_PROXY`、不跟随重定向，避免"本机地址"被代理/跳转带到云端
- 连通测试只对**地址未变**的端点复用已存密钥，改地址不会把旧密钥发过去
- 服务默认只绑定 `127.0.0.1`；改 `host` 为非回环地址必须显式设置
  `server.allow_non_localhost: true`（无鉴权，暴露即高危，风险自担）

## 📁 目录结构

```
live-clip-analyzer/
├── app/
│   ├── main.py                  # FastAPI 入口（启动自检：边界/工具链）
│   ├── config.py                # 配置加载（四级优先级 + 整体校验 + 指纹）
│   ├── database.py              # SQLite（tasks + axles，增量迁移）
│   ├── models.py                # 数据访问（事务批量创建、原子状态跃迁）
│   ├── api/                     # 任务 / 轴 / 导出 / 配置 / 文件浏览 / 诊断
│   ├── services/
│   │   ├── policy.py            # ★ 严格本地推理边界（地址 + 认证 + 传输约束）
│   │   ├── ai_client.py         # ★ 推理出口（阻断重定向/代理，统一错误）
│   │   ├── gpu_stage.py         # ★ 全局 GPU 阶段协调器
│   │   ├── llm_schema.py        # ★ 句 ID / token 预算 / 模型输出校验
│   │   ├── coverage.py          # ★ 覆盖率与部分失败
│   │   ├── validation.py        # ★ 配置与请求参数校验
│   │   ├── axle.py              # 自动打轴核心（找点 + 合并 + 静音精修）
│   │   ├── asr.py               # 本机 ASR API + SRT 字幕生成
│   │   ├── local_asr.py         # 本地 faster-whisper（缓存保留 / 覆盖率）
│   │   ├── danmaku.py           # 弹幕流式解析 + 轴内峰值
│   │   ├── ffmpeg_utils.py      # ffmpeg 封装（音频清单 / 编码判定）
│   │   └── exporter.py          # 切片导出（唯一文件名 + 临时文件）
│   ├── workers/                 # 后台任务流水线（含重新打轴单飞）
│   └── web/                     # 前端（无构建步骤）
├── tests/                       # 65 项回归（unittest + node vm）
├── docs/adr/                    # 架构决策记录（0001~0008）
├── data/                        # 任务产物（gitignore）
└── config.yaml
```

## 📚 项目文档

- [`docs/adr/`](docs/adr/)：架构决策记录（0006 架构基准、0007 目标边界、0008 本轮实施）
- [`CONTEXT.md`](CONTEXT.md)：领域术语表（轴 / 内容点 / 打轴 / 覆盖率等定义）
- [`docs/handoff/DS-local-inference-handoff.md`](docs/handoff/DS-local-inference-handoff.md)：交接任务书与实施状态

## ⚖️ 许可

本软件代码内容全部由 AI 生成，依据 **[MIT License](LICENSE)** 开源共享——
任何人可自由使用、修改与分发（含商用），只需保留版权声明与许可文本。
