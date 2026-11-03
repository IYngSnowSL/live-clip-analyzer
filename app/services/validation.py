"""配置与请求参数的统一校验（单一事实来源）。

设计要点（对应交接文档 S0/S1 与审查 R01）：
- 类型、范围、关联关系统一在这里校验，拒绝半合法配置落盘；
- 错误信息带字段名，配置页可直接展示；
- 只处理结构、不读取或打印任何密钥内容；
- 同时提供 coerce：把 YAML 里的 30.0 规整为 int 项，避免同一份配置两种形状。

入口：
- validate_config(cfg) -> 规整后的副本，失败抛 ConfigError
- validate_reaxle_overrides(overrides) -> 供“重新打轴”请求使用
- validate_clip_range / validate_review_bounds -> 导出与复核区间
"""
from __future__ import annotations

import math
from typing import Any

INFERENCE_MODES = {"strict_local", "allow_remote"}
RUNTIME_MODES = {"none", "external", "ollama", "managed"}
ASR_ENGINES = {"local", "api"}
AUTH_MODES = {"inherit", "none", "bearer"}
# 端点级 auth_mode 允许留空表示“继承全局 ai.auth_mode”
ENDPOINT_AUTH_MODES = AUTH_MODES | {""}


class ConfigError(ValueError):
    """配置非法。errors 为 [(字段, 说明), ...]，可逐条展示。"""

    def __init__(self, errors: list[tuple[str, str]]):
        self.errors = list(errors)
        detail = "; ".join(f"{field}: {msg}" for field, msg in self.errors)
        super().__init__(f"配置校验失败（{len(self.errors)} 项）：{detail}")

    def as_list(self) -> list[dict[str, str]]:
        return [{"field": f, "message": m} for f, m in self.errors]


class RequestError(ValueError):
    """请求参数非法（API 层转 400）。"""


def _finite(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def _as_int(value: Any) -> int | None:
    num = _finite(value)
    if num is None:
        return None
    if abs(num - round(num)) > 1e-9:
        return None
    return int(round(num))


def _as_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        low = value.strip().lower()
        if low in ("true", "1", "yes", "on"):
            return True
        if low in ("false", "0", "no", "off"):
            return False
    return None


def _get(node: Any, path: str) -> Any:
    cur = node
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


def _put(node: dict, path: str, value: Any) -> None:
    parts = path.split(".")
    cur = node
    for part in parts[:-1]:
        nxt = cur.get(part)
        if not isinstance(nxt, dict):
            nxt = {}
            cur[part] = nxt
        cur = nxt
    cur[parts[-1]] = value


_BOOL_FIELDS = (
    "server.allow_non_localhost",
    "asr.local_batched",
    "asr.local_fallback_cpu",
    "asr.simplified_chinese",
    "export.accurate",
    "inference.gpu_serial",
)
_INT_FIELDS = (
    "server.port",
    "asr.chunk_seconds",
    "asr.local_cpu_threads",
    "asr.local_beam_size",
    "asr.subtitle_max_chars",
    "axle.window_seconds",
    "axle.overlap_seconds",
    "axle.max_axles",
    "export.concurrency",
    "inference.text_concurrency",
    "inference.runtime_timeout_seconds",
    "ai.num_ctx",
    "axle.prompt_token_budget",
    "axle.output_reserve_tokens",
    "axle.prompt_safety_margin",
)


def coerce_config(cfg: dict) -> dict:
    """把布尔/整数项规整为标准类型；非法值原样保留，交给 validate_config 报错。"""
    cfg = dict(cfg or {})
    for field in _BOOL_FIELDS:
        val = _get(cfg, field)
        if val is None:
            continue
        parsed = _as_bool(val)
        if parsed is not None:
            _put(cfg, field, parsed)
    for field in _INT_FIELDS:
        val = _get(cfg, field)
        if val is None:
            continue
        parsed = _as_int(val)
        if parsed is not None:
            _put(cfg, field, parsed)
    return cfg


def validate_config(cfg: dict) -> dict:
    """校验整份配置并返回规整后的副本。失败抛 ConfigError（含全部错误）。"""
    cfg = coerce_config(cfg)
    errors: list[tuple[str, str]] = []

    def require(cond: bool, field: str, msg: str) -> None:
        if not cond:
            errors.append((field, msg))

    # ---- server ----
    port = _as_int(_get(cfg, "server.port"))
    require(port is not None and 1 <= port <= 65535, "server.port", "必须是 1~65535 的整数")
    require(_as_bool(_get(cfg, "server.allow_non_localhost")) is not None,
            "server.allow_non_localhost", "必须是布尔值")

    # ---- ai ----
    base_url = str(_get(cfg, "ai.base_url") or "").strip()
    require(base_url.startswith(("http://", "https://")), "ai.base_url",
            "必须以 http:// 或 https:// 开头")
    require(not any(ch.isspace() for ch in base_url), "ai.base_url", "不能包含空白字符")
    timeout = _finite(_get(cfg, "ai.timeout"))
    require(timeout is not None and 1.0 <= timeout <= 3600.0, "ai.timeout",
            "必须是 1~3600 秒内的有限数值")
    conc = _as_int(_get(cfg, "ai.concurrency"))
    require(conc is not None and 1 <= conc <= 32, "ai.concurrency", "必须是 1~32 的整数")
    auth_mode = str(_get(cfg, "ai.auth_mode") or "inherit")
    require(auth_mode in AUTH_MODES, "ai.auth_mode",
            "必须是 inherit / none / bearer 之一")
    for kind in ("llm", "vision", "asr"):
        ep_base = str(_get(cfg, f"ai.endpoints.{kind}.base_url") or "").strip()
        require(not ep_base or ep_base.startswith(("http://", "https://")),
                f"ai.endpoints.{kind}.base_url", "留空或 http(s):// 开头")
        ep_auth = _get(cfg, f"ai.endpoints.{kind}.auth_mode")
        if ep_auth is None:
            continue
        require(str(ep_auth) in ENDPOINT_AUTH_MODES, f"ai.endpoints.{kind}.auth_mode",
                "必须是 inherit / none / bearer / 留空 之一")

    # ---- inference ----
    mode = str(_get(cfg, "inference.mode") or "strict_local")
    require(mode in INFERENCE_MODES, "inference.mode",
            "必须是 strict_local / allow_remote 之一")
    text_conc = _as_int(_get(cfg, "inference.text_concurrency"))
    require(text_conc is not None and 1 <= text_conc <= 8,
            "inference.text_concurrency", "必须是 1~8 的整数（8GB 单卡建议 1）")
    runtime = str(_get(cfg, "inference.runtime") or "external").strip().lower()
    require(runtime in RUNTIME_MODES, "inference.runtime",
            "必须是 none / external / ollama / managed 之一")
    runtime_cmd = _get(cfg, "inference.runtime_command")
    require(runtime_cmd is None or isinstance(runtime_cmd, (list, tuple)),
            "inference.runtime_command", "必须是字符串数组")
    require(_as_bool(_get(cfg, "inference.gpu_serial")) is not None,
            "inference.gpu_serial", "必须是布尔值")

    # ---- asr ----
    engine = str(_get(cfg, "asr.engine") or "local")
    require(engine in ASR_ENGINES, "asr.engine", "必须是 local / api 之一")
    chunk = _as_int(_get(cfg, "asr.chunk_seconds"))
    require(chunk is not None and chunk > 0, "asr.chunk_seconds", "必须是正整数（秒）")
    max_chars = _as_int(_get(cfg, "asr.subtitle_max_chars"))
    require(max_chars is not None and max_chars >= 1, "asr.subtitle_max_chars",
            "必须是 ≥1 的整数（每行最大字符数）")
    beam = _as_int(_get(cfg, "asr.local_beam_size"))
    require(beam is not None and beam >= 1, "asr.local_beam_size", "必须是 ≥1 的整数")
    threads = _as_int(_get(cfg, "asr.local_cpu_threads"))
    require(threads is not None and threads >= 0, "asr.local_cpu_threads", "必须是 ≥0 的整数")
    vad = _finite(_get(cfg, "asr.local_vad_threshold"))
    require(vad is not None and 0.0 <= vad <= 1.0, "asr.local_vad_threshold", "必须是 0~1")
    for field in ("asr.local_batched", "asr.local_fallback_cpu", "asr.simplified_chinese"):
        require(_as_bool(_get(cfg, field)) is not None, field, "必须是布尔值")

    # ---- axle：长度约束（R08：硬上限独立生效，不被 target_max 抬高）----
    window = _as_int(_get(cfg, "axle.window_seconds"))
    require(window is not None and window >= 60, "axle.window_seconds", "必须是 ≥60 的整数（秒）")
    overlap = _as_int(_get(cfg, "axle.overlap_seconds"))
    require(overlap is not None and overlap >= 0, "axle.overlap_seconds", "必须是 ≥0 的整数")
    if window is not None and overlap is not None:
        require(overlap < window, "axle.overlap_seconds", "必须小于 axle.window_seconds")

    t_min = _finite(_get(cfg, "axle.target_min_seconds"))
    t_max = _finite(_get(cfg, "axle.target_max_seconds"))
    h_max = _finite(_get(cfg, "axle.hard_max_seconds"))
    min_axle = _finite(_get(cfg, "axle.min_axle_seconds"))
    require(t_min is not None and t_min > 0, "axle.target_min_seconds", "必须是 >0 的有限数值")
    require(t_max is not None and t_max > 0, "axle.target_max_seconds", "必须是 >0 的有限数值")
    require(h_max is not None and h_max > 0, "axle.hard_max_seconds", "必须是 >0 的有限数值")
    if t_min is not None and t_max is not None:
        require(t_min <= t_max, "axle.target_min_seconds", "必须 ≤ axle.target_max_seconds")
    if t_max is not None and h_max is not None:
        require(t_max <= h_max, "axle.target_max_seconds",
                "必须 ≤ axle.hard_max_seconds（硬上限不能被目标最长抬高）")
    require(min_axle is not None and min_axle >= 0, "axle.min_axle_seconds", "必须是 ≥0 的有限数值")
    if min_axle is not None and t_max is not None:
        require(min_axle <= t_max, "axle.min_axle_seconds", "不能大于 target_max_seconds")
    gap = _finite(_get(cfg, "axle.merge_gap_seconds"))
    require(gap is not None and gap >= 0, "axle.merge_gap_seconds", "必须是 ≥0 的有限数值")
    max_axles = _as_int(_get(cfg, "axle.max_axles"))
    require(max_axles is not None and max_axles >= 1, "axle.max_axles", "必须是 ≥1 的整数")

    # ---- token 预算：输入 + 输出预留 + 余量 必须装得进上下文（F06）----
    budget = _as_int(_get(cfg, "axle.prompt_token_budget"))
    require(budget is not None and budget >= 512, "axle.prompt_token_budget",
            "必须是 ≥512 的整数")
    reserve = _as_int(_get(cfg, "axle.output_reserve_tokens"))
    require(reserve is not None and reserve >= 128, "axle.output_reserve_tokens",
            "必须是 ≥128 的整数")
    margin = _as_int(_get(cfg, "axle.prompt_safety_margin"))
    require(margin is not None and margin >= 0, "axle.prompt_safety_margin",
            "必须是 ≥0 的整数")
    num_ctx = _as_int(_get(cfg, "ai.num_ctx"))
    require(num_ctx is not None and num_ctx >= 1024, "ai.num_ctx",
            "必须是 ≥1024 的整数（本地模型上下文窗口）")
    if all(v is not None for v in (budget, reserve, margin, num_ctx)):
        need = budget + reserve + margin
        require(need <= num_ctx, "axle.prompt_token_budget",
                f"输入预算 {budget} + 输出预留 {reserve} + 余量 {margin} = {need} "
                f"超过 ai.num_ctx={num_ctx}；请降低预算或提高上下文")

    # ---- export ----
    exp_conc = _as_int(_get(cfg, "export.concurrency"))
    require(exp_conc is not None and exp_conc >= 1, "export.concurrency", "必须是 ≥1 的整数")
    require(_as_bool(_get(cfg, "export.accurate")) is not None, "export.accurate", "必须是布尔值")

    if errors:
        raise ConfigError(errors)

    for field in _INT_FIELDS:
        val = _as_int(_get(cfg, field))
        if val is not None:
            _put(cfg, field, val)
    return cfg


def validate_axle_settings(settings: dict) -> dict:
    """校验合并后的完整打轴参数（F08：不能只验补丁，要先合并当前配置）。"""
    t_min = _finite(settings.get("target_min_seconds"))
    t_max = _finite(settings.get("target_max_seconds"))
    h_max = _finite(settings.get("hard_max_seconds"))
    min_axle = _finite(settings.get("min_axle_seconds"))
    window = _as_int(settings.get("window_seconds"))
    overlap = _as_int(settings.get("overlap_seconds"))
    errors: list[tuple[str, str]] = []
    if t_min is None or t_min <= 0:
        errors.append(("target_min_seconds", "必须是 >0 的有限数值"))
    if t_max is None or t_max <= 0:
        errors.append(("target_max_seconds", "必须是 >0 的有限数值"))
    if h_max is None or h_max <= 0:
        errors.append(("hard_max_seconds", "必须是 >0 的有限数值"))
    if t_min is not None and t_max is not None and t_min > t_max:
        errors.append(("target_min_seconds", "不能大于 target_max_seconds"))
    if t_max is not None and h_max is not None and t_max > h_max:
        errors.append(("target_max_seconds",
                       "不能大于 hard_max_seconds（硬上限不能被子类参数抬高）"))
    if min_axle is not None and t_max is not None and min_axle > t_max:
        errors.append(("min_axle_seconds", "不能大于 target_max_seconds"))
    if window is None or window < 60:
        errors.append(("window_seconds", "必须是 ≥60 的整数"))
    if overlap is None or overlap < 0 or (window is not None and overlap >= window):
        errors.append(("overlap_seconds", "必须是 ≥0 且小于 window_seconds"))
    if errors:
        raise ConfigError(errors)
    return dict(settings)


def validate_reaxle_overrides(overrides: dict[str, Any]) -> dict[str, Any]:
    """校验“重新打轴”请求覆盖参数（R01）。未传字段不参与，返回规整后的副本。"""
    out: dict[str, Any] = {}
    for key in ("target_min_seconds", "target_max_seconds"):
        if key not in overrides or overrides[key] is None:
            continue
        num = _finite(overrides[key])
        if num is None or num <= 0:
            raise RequestError(f"{key} 必须是 >0 的有限数值")
        out[key] = float(num)
    if overrides.get("fine_mode") is not None:
        if not isinstance(overrides["fine_mode"], bool):
            raise RequestError("fine_mode 必须是布尔值")
        out["fine_mode"] = overrides["fine_mode"]
    if "target_min_seconds" in out and "target_max_seconds" in out:
        if out["target_min_seconds"] > out["target_max_seconds"]:
            raise RequestError("目标最短必须 ≤ 目标最长")
    return out


def validate_clip_range(start: Any, end: Any) -> tuple[float, float]:
    """切片/复核区间校验：有限数值且 0 <= start < end。"""
    s = _finite(start)
    e = _finite(end)
    if s is None or e is None:
        raise RequestError("时间必须是有限数值")
    if s < 0:
        raise RequestError("开始时间不能为负数")
    if e <= s:
        raise RequestError("开始时间必须小于结束时间")
    return s, e


def validate_review_bounds(start: Any, end: Any, duration: float | None) -> tuple[float, float]:
    """复核区间：在区间校验之上加媒体时长上限（R02）。"""
    s, e = validate_clip_range(start, end)
    if duration is not None and math.isfinite(duration) and duration > 0:
        if e > duration + 0.001:
            raise RequestError(f"结束时间不能超过视频时长 {duration:.2f}s")
    return s, e
