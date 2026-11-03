# DSH 执行状态记录

按 [DSH 总执行任务书](DSH-next-tasks-2026-11-03.md) 的「执行记录格式」建立。
状态取值：`pending / implementing / implemented / verified / needs-fix / deferred-with-reason`。

> **本表只覆盖已实际处理的事项。** T00–T10 的其余任务尚未开始，不要据此认为已验收；
> 65 项旧回归通过也不等于真机验收。

| 任务ID | 当前状态 | 实施提交 | 验证方式/命令 | 证据文件 | 结论与限制 | 下一步 |
|---|---|---|---|---|---|---|
| H-config-local | pending | 无（未改动真实配置） | 只读核对 `config.local.yaml`（记录大小/mtime，不打印密钥）+ `python -m unittest discover -s tests -t . -v`（65 项通过） | [原交接任务书](DS-local-inference-handoff.md) 末节「config.local.yaml 的修改」 | 真实配置**逐字节未变**（565 字节 / 2026-10-30 12:53）；`ai.base_url` 仍指向云端，`ai.llm_model` 仍是云端模型名。strict_local 下任务会以「严格本地模式禁止访问」**明确失败且不发出任何请求**，不会回退云端 | 用户确认后按 H 节做最小字段更新：只改 `ai.base_url` / `ai.auth_mode` / `ai.llm_model` 三行，`ai.api_key` 原样保留；改完按三步验证（设置页边界 ✅ → 测试连接出现「生成探测通过」 → 运行诊断） |

## 为什么这一项是 pending 而不是 implemented

1. 原交接文档的硬要求：**不得清空、替换或输出用户原云端密钥来完成迁移**；
2. 新任务书 H 节的要求：**保留原云端凭据但不使用**，只更新必需的本地地址、模型/profile 与资源参数。
   两者一致——所以「迁移」必须是一次显式的最小字段更新，不能顺手重写整份配置；
3. 迁移后的 `ai.llm_model` 取决于实际安装的模型（4B / 9B / 其他 profile），
   而运行时（T06）尚未安装，此刻写死模型名只会把「模型不存在」变成更难读的错误；
4. 本机当前没有可用的本地文本服务，改完 `base_url` 会立刻在「连接被拒」处失败，
   与保持现状时的「被边界拒绝」相比没有额外验证价值。

## 详细内容（已写入原交接任务书）

[原交接任务书](DS-local-inference-handoff.md) 末节包含：

- 脱敏现状表：每个字段的当前值、与 strict_local 的关系；
- 方案 A（改文件三行）与方案 B（`LCA_*` 环境变量覆盖）两套最小改动；
- 改完的三步验证（边界可视化 / 生成探测 / 运行诊断），以及「能连上 ≠ 能用」的判据；
- 临时改回云端 `inference.mode: allow_remote` 的代价说明；
- 若确认由 DS 代改时的具体步骤（先备份、只改三行、密钥逐字节保留、改前改后脱敏对比）。

## 后续

一旦开始 T06/T07（安装运行时、真机接入），本行状态改为 `implementing`，
并在本表追加 `prepare → generate → release → next-ASR` 的实测记录与耗时/资源峰值。
