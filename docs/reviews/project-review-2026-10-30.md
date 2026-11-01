# live-clip-analyzer 项目检查与修改建议

检查日期：2026-10-30。基准：本地 main，提交 `be4b41f`，版本 v0.5.9。

业务主流程可运行，优先需要提高结果可靠性、任务管理和长视频处理能力。当前不足主要表现为：部分失败看起来像完整成功、边界数据缺少校验、并发请求可能串任务，以及部分时间精度在处理链路中丢失。

本轮只检查、验证和提出建议，没有修改业务源码，没有提交或推送。报告与验证证据保存在仓库外。

## 检查范围与证据

覆盖 `app/` 中的 API、数据层、任务流水线、全部业务服务、前端 JS/HTML/CSS，以及启动入口、依赖、默认配置、README、CHANGELOG、术语表和 ADR。以当前源码为准，未把旧版技能记录直接当作当前实现。

执行验证共记录 32 项：7 项通过检查，23 项问题观测，2 项测量。观测之间存在共同根因，不等同于 23 个独立缺陷。

- 使用隔离数据目录和合成的 36 秒 H.264/AAC 视频，通过应用正常创建任务接口启动流水线。
- 使用本机模拟 HTTP AI 服务，实际经过音频提取、AIClient 的 ASR/LLM 请求、打轴、弹幕标注和数据库保存。
- 验证任务最终完成并生成轴；SRT 与 CSV 的 UTF-8 BOM 正确；视频 Range 请求返回 206。
- 使用真实 FFmpeg 完成精切导出，生成非空 MP4。
- 验证配置字段的未传、掩码、显式清空行为；补跑前后真实配置文件 SHA-256 一致。
- 使用 Node vm 执行真实 `app.js`，验证异步竞态、请求参数和表格文本；静态 HTML 引用的元素 ID 与 JS 匹配。
- Python 语法解析和 `node --check` 通过。

限制：没有调用付费 ASR/LLM，没有实测 GPU 转写质量，没有对数小时录像做内存压力测试，也没有用真实浏览器进行布局、键盘交互和完整跨站攻击验证。Node vm 验证不代表浏览器视觉验收；模拟 AI 跑通不代表内容识别质量合格。本项目没有现成测试套件，本轮属于临时验证。

后端证据：[project-audit-evidence.json](C:/Users/pc/.codex/visualizations/2026/10/30/01a18cd1-fcc8-7370-a4fc-94a3e518309e/project-audit-evidence.json)。前端证据：[project-audit-frontend-evidence.json](C:/Users/pc/.codex/visualizations/2026/10/30/01a18cd1-fcc8-7370-a4fc-94a3e518309e/project-audit-frontend-evidence.json)。

## 建议优先修复：P1

### 1. 后端配置和重打参数缺少范围、类型及关联校验

**证据：已复现。** `subtitle_max_chars=-1`、目标最短 -1、目标最长 0 和未知 ASR 引擎均可通过配置接口保存，返回 200。重打请求也没有正数和最短/最长关系约束。

负字幕宽度可能产生空输出，未知引擎会进入本地分支；非法目标长度在特定长片段拆分路径中可能使循环无法前进。这一循环风险来自静态分析，未实际运行危险用例。

**建议：** 使用同一套配置模型校验 API、YAML 和环境变量；字幕宽度使用正整数，引擎使用枚举，时间必须为有限正数，并统一校验 min ≤ max ≤ hard_max。先校验完整配置再落盘，采用临时文件替换方式保存。

位置：[配置请求模型](D:/GitRepository/live-clip-analyzer/app/api/config.py:108)、[重打请求模型](D:/GitRepository/live-clip-analyzer/app/api/axles.py:51)、[拆分循环](D:/GitRepository/live-clip-analyzer/app/services/axle.py:175)。

### 2. 复核接口会保存无效时间，也会对不存在的轴返回成功

**证据：已复现。** 原轴结束 24 秒，仅提交 `{start:30}`，接口返回 200，数据库留下开始 30、结束 24 的区间。复核一个不存在的 axle_id 也返回 200。当前只在请求同时携带起止值时比较二者，没有合并数据库中的有效值。

**建议：** 先读取属于当前任务的轴，合并已有复核值和新值，再验证 `0 ≤ start < end ≤ 视频时长`；不存在时返回 404。导出自定义区间也应复用这套有限数值与时长上限校验。

位置：[review_axle](D:/GitRepository/live-clip-analyzer/app/api/axles.py:69)、[更新复核值](D:/GitRepository/live-clip-analyzer/app/models.py:147)。

### 3. 重新打轴排队期间可以重复启动，并丢失后台任务追踪

**证据：已复现。** 占满任务槽时，同一已完成任务可连续启动两个重打协程，数据库仍显示 done。追踪字典只保存后一个协程；前一个结束时的无条件 `pop` 又会把后一个移除。

这会带来重复 LLM 请求、结果互相覆盖，以及强制删除无法取消所有执行的问题。

**建议：** 接收请求时立即原子地转入 pending，按 task_id 限制单次执行；清理回调只移除自己对应的协程。取消后等待清理完成再删除任务目录。前端确认按钮也需防重复提交。

位置：[重打接口](D:/GitRepository/live-clip-analyzer/app/api/axles.py:58)、[start_reaxle](D:/GitRepository/live-clip-analyzer/app/workers/task_runner.py:179)、[确认按钮](D:/GitRepository/live-clip-analyzer/app/web/app.js:582)。

### 4. 长视频 Range 预览一次性读入请求范围，可能占用大量内存

**证据：已复现读取方式，未做大文件压力测试。** `Range: bytes=0-` 对 1 MiB 文件生成了包含完整 1 MiB 的 `Response.body`。源码中的 `f.read(chunk_size)` 在相同请求下会读取文件剩余全部内容，而且发生在异步接口内。

对数 GB 录播，这会形成数 GB 分配并阻塞事件循环。

**建议：** 使用有 Range 支持的流式文件响应，或实现有界缓冲的流式读取；保留 206、416、后缀范围和取消处理的验证。

位置：[_range_response](D:/GitRepository/live-clip-analyzer/app/api/axles.py:130)。

### 5. ASR 块或 LLM 窗口部分失败时，最终仍可能显示普通“完成”

**证据：LLM 部分失败已复现，ASR 路径静态确认。** 两个窗口中一个失败、另一个成功时，找点正常返回剩余结果；失败只打印日志。云端 ASR 跳过失败块，本地 ASR 跳过缺失结果，流水线最终也没有覆盖率或警告字段。

用户可能把缺少一段录像的结果当成整场已完整分析；重打只复用缺失的 ASR 缓存，无法补回漏转内容。

**建议：** 持久化每块/每窗成功与失败状态，记录未覆盖时间区间；报告显示“部分完成”，支持仅补失败块。空白静音块与实际失败必须区分。

位置：[云端 ASR](D:/GitRepository/live-clip-analyzer/app/services/asr.py:11)、[本地 ASR](D:/GitRepository/live-clip-analyzer/app/services/local_asr.py:375)、[LLM 窗口](D:/GitRepository/live-clip-analyzer/app/services/axle.py:91)、[最终状态](D:/GitRepository/live-clip-analyzer/app/workers/task_runner.py:166)。

### 6. 本地重试删除了成功输出，破坏了 --skip 仅补缺失块的约定

**证据：通过模拟外部程序文件行为复现，未启动真实 Whisper。** 第一轮有一个块成功时，`_collect_results` 读取后立即删除 JSON；第二轮扫描目录时，该块又没有 JSON，所以会再次转写。两轮执行均包含已完成的 chunk_0000。

**建议：** 保留成功块的结果文件直到整任务结束，或把缺失块单独放进本轮输入目录；CPU 回退也只处理缺失块。最终统一清理。

位置：[_collect_results](D:/GitRepository/live-clip-analyzer/app/services/local_asr.py:171)、[_batch_transcribe](D:/GitRepository/live-clip-analyzer/app/services/local_asr.py:191)。

### 7. 音频块偏移可能累积漂移，末尾不足 1 秒还会漏切

**证据：漂移为真实 FFmpeg 测量；尾部漏切由受控时长输入复现。** 按 10 秒切块时，前三块各被探测为 10.044 秒。后续转写按“实际块时长累加”，最后一块的偏移变成 30.132 秒，而提取起点是 30 秒。长录像有更多块时可能累积偏移。

另外，10.5 秒视频按 10 秒切块只生成一个块，末尾 0.5 秒被 `余数 > 1` 的计数规则丢弃。

**建议：** 提取时保存原视频坐标下的块起点和终点清单，以它映射转写时间；不用编码后容器时长累加全局偏移。块数使用向上取整，末尾不足整块也处理。

位置：[块数计算](D:/GitRepository/live-clip-analyzer/app/services/ffmpeg_utils.py:170)、[云端偏移](D:/GitRepository/live-clip-analyzer/app/services/asr.py:44)、[本地偏移](D:/GitRepository/live-clip-analyzer/app/services/local_asr.py:388)。

## 下一批修复：P2

### 8. 目标时长和硬上限的实际含义与设置不一致

**已复现。** 设置目标最长 60 秒，输入一个 300 秒内容点，仍返回一个 300 秒轴；只有超过 hard_max 才拆。`hard_max = max(target_max, hard_max)` 又允许目标最长把硬上限抬高：硬上限 3600 时可输出 4000 秒轴。

**建议：** 先明确目标是软约束还是保证值；硬上限必须独立生效。若最长值承诺约束结果，合并和拆分后都需验证。静音精修后也重新检查长度。

位置：[merge_points](D:/GitRepository/live-clip-analyzer/app/services/axle.py:148)。

### 9. 给 LLM 的字幕只有句子起点，无法可靠选择句末

**静态分析。** 提示词要求结束时间取自字幕中已有时间戳，但 `_window_text` 只展示每句 start。选择最后一句的 start 作为 end 会漏掉该句；云端接口若只返回全文，降级成一个长 segment，问题更明显。小时以上跨度也无法在单个默认 600 秒窗口中直接获得完整上下文。

**建议：** 用句子 ID 和完整 start/end 展示字幕，让模型选起止句子 ID，再由程序映射时间。对无时间戳的全文响应标记精度不足，选择支持带时间戳输出的转写方案。

位置：[_window_text](D:/GitRepository/live-clip-analyzer/app/services/axle.py:64)、[全文响应降级](D:/GitRepository/live-clip-analyzer/app/services/asr.py:82)。

### 10. 模型输出缺少结构和数值校验

**已复现。** 模型返回 `score:"high"` 会触发 ValueError，不能只丢弃坏条目。代码还默认 points 为对象列表，也没有严格校验分数范围、有限值、时间戳格式和所属窗口。

**建议：** 为模型响应定义 schema，逐条校验；坏条目跳过并记录警告，必要时仅重试该窗口。返回的时间必须落在窗口与实际媒体范围内。

位置：[模型结果读取](D:/GitRepository/live-clip-analyzer/app/services/axle.py:103)。

### 11. 批量创建失败会留下已启动任务，文件校验也不一致

**已复现。** 请求包含“存在的视频 + 不存在的视频”，接口返回 400，但第一个任务已入库并调用启动函数；用户重试可能重复分析。单任务还会把目录接受为视频。批量的显式弹幕路径未像单任务一样检查存在性。

**建议：** 先统一验证整批路径、文件类型和弹幕，再事务性创建；或者明确返回逐项成功/失败结果，避免整体失败掩盖部分成功。增加重复路径去重。

位置：[批量创建](D:/GitRepository/live-clip-analyzer/app/api/tasks.py:49)、[单任务创建](D:/GitRepository/live-clip-analyzer/app/api/tasks.py:73)。

### 12. 快速切换任务时，字幕和导出结果会串用

**Node vm 已复现。** A 的字幕请求发出后切到 B，A 的延迟响应仍写入 B 页面。A 的导出文件返回后，链接甚至会被拼成 `/api/tasks/B/exports/A.mp4`。已有 reportToken 没有覆盖这些子请求和导出完成回调。

**建议：** 请求开始时捕获 task_id 和 token，响应写界面前双重校验；渲染函数显式接收 task_id。复核弹窗、导出回调、自动关联弹幕和文件浏览请求都采用同一规则。

位置：[loadExportResults](D:/GitRepository/live-clip-analyzer/app/web/app.js:378)、[exportAxleIds](D:/GitRepository/live-clip-analyzer/app/web/app.js:388)、[loadSubtitle](D:/GitRepository/live-clip-analyzer/app/web/app.js:515)。

### 13. 自动关联弹幕会覆盖手动输入，也可能残留旧视频的弹幕

**覆盖已由 Node vm 复现；残留路径静态确认。** 手动选择的 XML 会被同名检测响应直接替换；换成没有同名 XML 的视频时，旧弹幕值没有自动清除。多选后也只隐藏提示，仍可能提交上次自动填入的同一 XML 给整批视频。

**建议：** 记录值的来源：手动输入优先；自动值随视频变化更新或清空；批量默认逐视频关联，不把单视频的自动值提升为整批共享值。

位置：[addVideoChips](D:/GitRepository/live-clip-analyzer/app/web/app.js:634)、[checkSiblingDanmaku](D:/GitRepository/live-clip-analyzer/app/web/app.js:649)。

### 14. 不勾选精切不一定执行快切

**Node vm 已复现。** 勾选时前端发送 `accurate:true`，未勾选时不发送字段。如果全局设置为精切，后端会继续使用 true，界面显示与实际执行不一致。

**建议：** 初始化报告复选框为当前默认值，每次导出明确发送 true 或 false；结果说明实际采用的模式，以及快切失败后是否回退重编码。

位置：[导出请求参数](D:/GitRepository/live-clip-analyzer/app/web/app.js:397)、[后端模式选择](D:/GitRepository/live-clip-analyzer/app/api/export.py:84)。

### 15. 导出列表刷新后丢失小数时间，失败文件也可能展示不完整

**小数丢失已复现。** 导出接口返回 1.25～20.75 秒；刷新列表后变成 1～20 秒，因为优先从整数文件名解析，忽略已保存的精确元数据。

失败项还依赖文件存在才进入列表：没生成文件的失败可能消失，失败留下的残片可能仍列出。后两点来自静态分析。

**建议：** 优先使用元数据里的精确起止；按导出作业记录保存所有成功/失败结果，文件名仅用于兼容旧数据；失败输出先写临时文件，成功后再改为最终名。

位置：[list_exports](D:/GitRepository/live-clip-analyzer/app/api/export.py:121)。

### 16. “复制全部”的 TSV 遇到换行或制表符会破坏表格

**Node vm 已复现。** 一条轴的推荐理由包含换行时，原本两行的表头+数据变成三行。标题里的制表符同样会增加列。直接粘贴表格时会错位。

**建议：** 导出前处理制表符、回车和换行，并定义粘贴表格所需的单元格规则；与 CSV 保持一致的公式前缀处理。提供正式文件导出可作为补充。

位置：[buildAxlesTsv](D:/GitRepository/live-clip-analyzer/app/web/app.js:282)。

### 17. 弹幕峰值标记可能落在轴区间外

**已复现。** 轴为 0～24 秒，find_peaks 返回 30 秒，因为使用整分钟桶中点。峰值点击会跳出当前切片，桶内落在轴外的弹幕也可能影响计数。

**建议：** 在轴区间内聚合更细的秒级桶，返回实际位于轴内的峰值时刻；至少限制返回时间，并明确统计粒度。异常/非有限时间应丢弃，密度数组按视频时长限制。

位置：[find_peaks](D:/GitRepository/live-clip-analyzer/app/services/danmaku.py:46)、[build_density](D:/GitRepository/live-clip-analyzer/app/services/danmaku.py:33)。

### 18. 位于盘符根目录的视频会算出无效目录

**Node vm 已复现。** `dirOf('D:\\video.mp4')` 返回 `D:`，而后端只接受绝对目录路径，导致浏览器打开位置错误或退回磁盘列表。

**建议：** 保留 Windows 根路径末尾反斜杠，并覆盖 UNC 共享路径和 POSIX 根目录。

位置：[dirOf](D:/GitRepository/live-clip-analyzer/app/web/app.js:688)。

### 19. 并发导出可能同名覆盖，元数据更新也不是原子的

**静态分析。** 文件名采用序号和整数秒；先判断是否存在再写文件，无法阻止同时请求选中同一个尚不存在的路径。备用后缀只精确到秒，FFmpeg 使用 -y。元数据使用“读、合并、整文件写回”，并发可能丢更新。

**建议：** 每次导出独立 job_id/子目录，使用随机唯一文件名或原子占位；同任务导出按需串行，元数据进数据库或原子写并加锁。导出状态应独立于长 HTTP 请求，避免前端超时后重复启动。

位置：[export_clips](D:/GitRepository/live-clip-analyzer/app/services/exporter.py:69)、[导出元数据保存](D:/GitRepository/live-clip-analyzer/app/api/export.py:98)。

### 20. “转为 MP4”不保证浏览器能播放

**静态分析，未用 HEVC 样本验证浏览器兼容性。** `convert_to_mp4` 优先 copy；某些浏览器不支持的编码仍可成功装进 MP4，因 FFmpeg 没报错而不会回退 H.264/AAC。

**建议：** 转封装前按编码判断，区分“可封装”和“目标浏览器可播放”；预览必要时单独生成 H.264/AAC，导出继续使用原始素材以避免不必要的质量损失。

位置：[convert_to_mp4](D:/GitRepository/live-clip-analyzer/app/services/ffmpeg_utils.py:115)。

### 21. 重新打轴会转换缓存文本，但不会刷新旧 SRT

**静态确认。** 正常任务会将转简后的文本写成 SRT；重打也做繁简转换，但没有调用 save_srt，报告可能出现轴分析使用简体、字幕页仍是旧繁体的情况。

**建议：** 将缓存文本规范化和字幕生成抽成共享步骤；提供独立的“重新生成字幕”操作，并记录字幕处理版本。避免为刷新字幕而再次调用 LLM。

位置：[正常字幕生成](D:/GitRepository/live-clip-analyzer/app/workers/task_runner.py:144)、[重打流程](D:/GitRepository/live-clip-analyzer/app/workers/task_runner.py:196)。

### 22. 测试连接会把已存密钥隐式发送给新填写的地址

**假密钥 HTTP 行为已复现，未证明真实浏览器跨站利用。** 请求传入任意 base_url 且 api_key 为空时，后端自动取本机对应密钥并发送。禁重定向只限制跳转，没有将凭据限制在原配置来源。当前服务也没有 Host/Origin 校验。

这是地址编辑错误、非本地部署以及恶意来源访问时值得收紧的边界。默认绑定回环地址已经减少了暴露面，不应把本次发现表述成“任何网页均可直接偷密钥”。缺少 Content-Type 的跨来源样式请求，在本机版本的验证中返回 422。

**建议：** 地址发生变化时不要自动复用旧来源密钥；明确凭据与来源绑定。增加允许的 Host/Origin 校验，本地请求使用会话令牌；如要支持局域网，先引入鉴权。保留用户显式配置私有兼容接口的能力。

位置：[test_connection](D:/GitRepository/live-clip-analyzer/app/api/config.py:184)、[绑定保护](D:/GitRepository/live-clip-analyzer/app/config.py:48)。

## 工程与产品改进建议

这些是改进方向，不全部属于已复现缺陷。

1. **建立少量有价值的回归测试和 CI。** 首批固定本轮最关键的用例：时间区间校验、同任务重打互斥、部分失败、音频坐标、配置字段隔离和异步任务切换。无需用大量镜像实现的测试堆数量。
2. **保存阶段状态和可恢复缓存。** 每个任务记录配置快照、源文件大小/修改时间或指纹、音频块清单、模型及处理版本；服务重启后支持恢复失败阶段。跨任务复用应先验证源文件和配置匹配。
3. **改进内容合并和边界解释。** 目前按时间间隔合并，可能把不同话题拼在一起；长轴拆分后沿用同一套标题/理由，且可能切在句中。建议按字幕句子和话题语义对齐，为合并/拆分后的结果重新归纳理由。
4. **改善进度、诊断和资源管理。** 展示已转写分钟数、块/窗覆盖率、GPU 等待原因、失败重试次数；支持清理缓存但保留轴和复核。限制跨任务的总 AI/FFmpeg 并发，避免每任务上限叠加。
5. **减少设置和安装摩擦。** 本地程序只自动探测一个作者机器目录与 PATH，设置页却没有 exe 路径和设备选项。增加本地引擎诊断、可执行文件选择、模型完整性检查和 CPU/CUDA 说明；隐藏暂未使用的视觉设置，减少新用户配置负担。
6. **同步文档和依赖策略。** README 中仍有“查看按钮”“按评分排序”“默认模型路径一般无需修改”“自动回退 CPU”等与现有行为不符的描述；ADR-0006 正文保留旧时长，与顶部修订并存。统一当前说明，历史决策清楚标为历史；记录验证过的 Python/依赖组合，避免只设置下限导致安装行为随版本变化。

另一个结构改进是将配置加载、配置写入、数据库和任务调度的路径作为同一个应用上下文注入，减少独立导入 PROJECT_ROOT 和模块级状态带来的隔离困难。

## 建议实施顺序

- **第一批：校验和任务可靠性。** 修 1、2、3、5、11，建立相应回归用例，先防止无效结果和重复执行。
- **第二批：长视频与转写。** 修 4、6、7、9，补音频块清单和完整性显示。
- **第三批：实际操作体验。** 修 12～18、21，以及模型输出校验，统一前端异步请求的任务归属。
- **第四批：边界质量与导出。** 明确 8 的长度约定，改善语义合并、独立导出作业、预览兼容性和凭据来源约束，再同步文档。

继续保留 FastAPI + SQLite + 原生 JS 的结构即可，上述问题大多能逐项修复，不需要整体重写。

## 检查期间的配置恢复说明

一次配置测试的路径隔离不完整：配置读取模块的 PROJECT_ROOT 已重定向，但配置 API 单独导入的 PROJECT_ROOT 没有重定向，导致测试值写入真实 config.local.yaml 的全局密钥和 LLM 密钥覆盖项。

已停止该轮写入，从本项目此前的配置记录找回全局密钥、移除测试添加的 LLM 覆盖，并保留当前的 ASR 模型设置与其余配置。修正验证脚本后，补跑前后真实配置内容哈希一致。经用户明确授权，仅向原配置的硅基流动 `/models` 做了一次只读请求，返回 HTTP 200，模型列表结构有效。未在报告或验证证据中写入真实密钥。

该误写属于本轮验证脚本的疏漏，不作为项目自动丢失密钥的缺陷结论。配置路径依赖统一化的建议，是为了让应用和测试更容易可靠隔离。
