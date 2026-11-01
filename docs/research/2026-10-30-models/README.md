# 模型盘点与调研资料

2026-10-30 开始核查，2026-10-31 整理交接。仅研究与文档，无产品代码改动、模型下载或推理。

- [给 DS 的交接任务书](../../handoff/DS-local-inference-handoff.md)：用户决策、阶段任务、22 项问题与 6 项改进、验证隔离要求。
- [本机模型清单](local-model-inventory.md)：实际路径、用途、复用判断与扫描范围。
- [B 站与 GitHub 候选清单](model-survey.md)：模型/运行工具/工程参考分列，10 个视频与 22 个成功核实的仓库。
- 原始数据：`local-model-scan.json`、`local-model-files.csv`、`local-model-classified.json/csv`、`runtime-snapshot.json`、`safetensors-headers.json`、`archive-indexes.json`、`duplicate-weight-hashes.json`。
- 外部来源证据：`github-metadata.json/csv`、`bilibili-metadata.json`。查询失败如实保留，未计入成功条目。
- 路径复查：`core-path-recheck-2026-10-31.json`；补扫资料见 `recheck-2026-10-31/`。

目录日期用于稳定归档；以各文件采集时间及文档复核日期判断时效。原审查报告在 `docs/reviews/`，未被本调研覆盖。

研究脚本：`inventory_models.py` 枚举本机元数据；`classify_inventory.py` 分类、读取 ZIP 索引、计算指定文件哈希；`inspect_runtime.py` 读取白名单设置与硬件；`survey_github.py`、`survey_bilibili.py` 查询公开元数据；`render_tables.py` 生成文档表格。它们不安装或加载模型，也不属于应用运行依赖。重跑时先保留旧快照，扫描可指定独立输出目录。
