"""OpenAI 兼容 API 客户端：统一 AI 能力门面（严格本地边界执行点）。

对外提供语义化能力接口：
- analyze_document：文档 / 字幕分析（LLM）
- chat / chat_json：原始对话
- transcribe：语音转写（ASR 模型）
- probe：本地服务能力自检（模型列表 + 真实生成 + JSON + 模型身份 + 耗时）

边界（ADR-0008）：**所有**推理请求都在这里出网。构造时按 InferencePolicy 钉死
每个端点的目标地址与认证方式，运行时不再二次继承：
- strict_local 下非回环目标直接失败，不回退云端；
- 本地回环目标不会拿到云端密钥（除非显式 auth_mode=bearer 且配了端点密钥）；
- 禁止跟随重定向；严格模式下不读系统代理环境变量。
"""
from __future__ import annotations

import asyncio
import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from .policy import InferencePolicy, PolicyViolation, Target

BT = chr(96)  # 反引号字符，用来拼代码围栏正则


class AIError(Exception):
    """推理调用失败。status_code 为 HTTP 状态码（网络/策略错误时为 None）。"""

    def __init__(self, message: str, status_code: int | None = None,
                 kind: str = "", policy: bool = False):
        super().__init__(message)
        self.status_code = status_code
        self.kind = kind
        self.policy = policy


def _cfg_get(node, path: str, default=None):
    cur = node
    for part in path.split("."):
        if isinstance(cur, dict):
            cur = cur.get(part)
        else:
            cur = getattr(cur, part, None)
        if cur is None:
            return default
    return cur


def _as_float(value, default: float) -> float:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return default
    return num if num == num and abs(num) != float("inf") else default


_REASONING_RE = re.compile(r"<think\b[^>]*>.*?</think\s*>", re.IGNORECASE | re.DOTALL)
_FENCE_RE = re.compile("^" + BT * 3 + r"[a-zA-Z0-9_-]*\s*|\s*" + BT * 3 + "$")


def strip_reasoning(text: str) -> str:
    """去掉思维链块（本地模型常见）。只删推理通道，不改变正文结构。"""
    return _REASONING_RE.sub("", text or "").strip()


@dataclass
class Endpoint:
    kind: str
    target: Target | None
    model: str = ""
    error: str = ""
    client: httpx.AsyncClient | None = field(default=None, repr=False)

    @property
    def allowed(self) -> bool:
        return self.target is not None and not self.error


class AIClient:
    """按配置构造各能力端点；构造不失败，首次使用才暴露该端点的策略错误。"""

    def __init__(self, cfg):
        """cfg 为整份配置（需要 inference.mode 与 ai.*）。"""
        self.cfg = cfg
        ai_cfg = _cfg_get(cfg, "ai", {}) or {}
        self.policy = InferencePolicy(cfg)

        base_url = str(_cfg_get(ai_cfg, "base_url", "") or "").strip()
        if not base_url:
            raise AIError("config ai.base_url 不能为空")
        self.base_url = base_url.rstrip("/")
        self.global_key = str(_cfg_get(ai_cfg, "api_key", "") or "")
        self.global_auth = str(_cfg_get(ai_cfg, "auth_mode", "inherit") or "inherit")
        self.llm_model = str(_cfg_get(ai_cfg, "llm_model", "") or "")
        self.vision_model = str(_cfg_get(ai_cfg, "vision_model", "") or "")
        self.asr_model = str(_cfg_get(ai_cfg, "asr_model", "") or "")
        self.timeout = max(10.0, min(_as_float(_cfg_get(ai_cfg, "timeout"), 300.0), 3600.0))
        self.concurrency = max(1, min(int(_as_float(_cfg_get(ai_cfg, "concurrency"), 2)), 32))

        self.endpoints: dict[str, Endpoint] = {}
        for kind in ("llm", "vision", "asr"):
            self.endpoints[kind] = self._build_endpoint(kind, ai_cfg)

    def _build_endpoint(self, kind: str, ai_cfg) -> Endpoint:
        ep_cfg = _cfg_get(ai_cfg, "endpoints." + kind, {}) or {}
        base = str(ep_cfg.get("base_url") or "").strip() or self.base_url
        model = {"llm": self.llm_model, "vision": self.vision_model,
                 "asr": self.asr_model}.get(kind, "")
        try:
            target = self.policy.resolve_target(
                kind, base,
                str(ep_cfg.get("api_key") or ""),
                str(ep_cfg.get("auth_mode") or ""),
                self.global_key, self.global_auth,
            )
            headers: dict[str, str] = {}
            if target.send_auth:
                key = str(ep_cfg.get("api_key") or "").strip() or self.global_key
                headers["Authorization"] = "Bearer " + key
            client = httpx.AsyncClient(
                base_url=target.base_url,
                headers=headers,
                timeout=self.timeout,
                **self.policy.http_kwargs(),
            )
            return Endpoint(kind=kind, target=target, model=model, client=client)
        except PolicyViolation as exc:
            # 不在构造期抛：reaxle 只需要 llm 端点，ASR 端点非法不应连带失败
            return Endpoint(kind=kind, target=None, model=model, error=str(exc))

    async def close(self) -> None:
        for ep in self.endpoints.values():
            if ep.client is not None:
                try:
                    await ep.client.aclose()
                except Exception:  # noqa: BLE001
                    pass
                ep.client = None

    def _endpoint(self, kind: str) -> Endpoint:
        ep = self.endpoints.get(kind) or self.endpoints["llm"]
        if not ep.allowed:
            raise AIError(kind + " 端点不可用：" + ep.error, kind=kind, policy=True)
        return ep

    def describe(self) -> dict:
        return {
            "policy": self.policy.describe(),
            "endpoints": [
                {
                    "kind": ep.kind,
                    "allowed": ep.allowed,
                    "model": ep.model,
                    "error": ep.error,
                    **({"target": ep.target.as_dict()} if ep.target else {}),
                }
                for ep in self.endpoints.values()
            ],
            "concurrency": self.concurrency,
            "timeout": self.timeout,
        }

    # ---------------- HTTP 基础 ----------------

    async def _post_json(self, kind: str, path: str, payload: dict,
                         retries: int = 3) -> dict:
        ep = self._endpoint(kind)
        client = ep.client
        last_exc: AIError | None = None
        for attempt in range(retries):
            try:
                resp = await client.post(path, json=payload)
            except httpx.HTTPError as exc:
                last_exc = AIError(
                    "API " + path + " 网络错误: " + type(exc).__name__ + ": " + str(exc),
                    kind=kind)
                if attempt < retries - 1:
                    await asyncio.sleep(2 ** attempt)
                    continue
                raise last_exc
            if 300 <= resp.status_code < 400:
                raise AIError(
                    "API " + path + " 返回重定向 " + str(resp.status_code) +
                    "，已按策略拒绝跟随（Location: " +
                    str(resp.headers.get("location", ""))[:120] + "）",
                    status_code=resp.status_code, kind=kind, policy=True)
            if resp.status_code < 300:
                try:
                    return resp.json()
                except ValueError as exc:
                    raise AIError("API " + path + " 返回非 JSON: " + resp.text[:200],
                                  status_code=resp.status_code, kind=kind) from exc
            text = resp.text[:500]
            last_exc = AIError("API " + path + " 返回 " + str(resp.status_code) + ": " + text,
                               status_code=resp.status_code, kind=kind)
            if resp.status_code in (429, 500, 502, 503) and attempt < retries - 1:
                await asyncio.sleep(2 ** attempt)
                continue
            raise last_exc
        raise last_exc if last_exc else AIError("API " + path + " 请求失败", kind=kind)

    async def _get_json(self, kind: str, path: str) -> dict:
        ep = self._endpoint(kind)
        try:
            resp = await ep.client.get(path)
        except httpx.HTTPError as exc:
            raise AIError("API " + path + " 网络错误: " + type(exc).__name__ + ": " + str(exc),
                          kind=kind) from exc
        if 300 <= resp.status_code < 400:
            raise AIError("API " + path + " 返回重定向 " + str(resp.status_code) + "，已按策略拒绝跟随",
                          status_code=resp.status_code, kind=kind, policy=True)
        if resp.status_code >= 300:
            raise AIError("API " + path + " 返回 " + str(resp.status_code) + ": " + resp.text[:300],
                          status_code=resp.status_code, kind=kind)
        try:
            return resp.json()
        except ValueError as exc:
            raise AIError("API " + path + " 返回非 JSON: " + resp.text[:200],
                          status_code=resp.status_code, kind=kind) from exc

    # ---------------- 对话 ----------------

    async def chat_ex(self, messages: list[dict], model: str | None = None,
                      temperature: float = 0.3, max_tokens: int = 1200,
                      json_mode: bool = False, kind: str = "llm") -> dict:
        """带元信息的对话调用：内容 + finish_reason + 实际模型名（F02）。

        截断必须能被上层识别：finish_reason=length 时不能当成"分析完成"。
        """
        ep = self._endpoint(kind)
        model = model or ep.model
        if not model:
            raise AIError(kind + " 未配置模型名（ai." + kind + "_model）", kind=kind)
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        try:
            data = await self._post_json(kind, "/chat/completions", payload)
        except AIError as exc:
            # 部分本地服务不支持 response_format：仅在"参数被拒"时退一步重试
            if json_mode and exc.status_code in (400, 404, 422):
                payload.pop("response_format", None)
                data = await self._post_json(kind, "/chat/completions", payload)
            else:
                raise
        choices = data.get("choices") or []
        if not choices:
            raise AIError(kind + " 返回空 choices（模型 " + repr(model) + "）", kind=kind)
        choice = choices[0] or {}
        message = choice.get("message") or {}
        content = strip_reasoning(message.get("content") or "")
        return {
            "content": content,
            "finish_reason": str(choice.get("finish_reason") or ""),
            "model": str(data.get("model") or model),
            "usage": data.get("usage") or {},
        }

    async def chat(self, messages: list[dict], model: str | None = None,
                   temperature: float = 0.3, max_tokens: int = 1200,
                   json_mode: bool = False, kind: str = "llm") -> str:
        result = await self.chat_ex(messages, model=model, temperature=temperature,
                                    max_tokens=max_tokens, json_mode=json_mode, kind=kind)
        return result["content"]

    async def chat_json(self, messages: list[dict], model: str | None = None,
                        temperature: float = 0.3, max_tokens: int = 1200,
                        kind: str = "llm") -> dict:
        content = await self.chat(messages, model=model, temperature=temperature,
                                  max_tokens=max_tokens, json_mode=True, kind=kind)
        return extract_json(content)

    # ---------------- 能力接口 ----------------

    async def analyze_document(self, text: str, instruction: str,
                               json_mode: bool = False, model: str | None = None,
                               max_tokens: int = 1600) -> str | dict:
        """文档 / 字幕分析：把 instruction + text 组合成 prompt 调 LLM。"""
        prompt = instruction + "\n\n【文档内容】\n" + text
        messages = [
            {"role": "system", "content": "你是专业的文档分析助手，只根据给定内容作答。"},
            {"role": "user", "content": prompt},
        ]
        if json_mode:
            return await self.chat_json(messages, model=model, max_tokens=max_tokens, kind="llm")
        return await self.chat(messages, model=model, max_tokens=max_tokens, kind="llm")

    async def analyze_document_ex(self, text: str, instruction: str,
                                  json_mode: bool = False, model: str | None = None,
                                  max_tokens: int = 1600, kind: str = "llm") -> dict:
        """文档分析的结构化版本：内容 + finish_reason + 解析结果（F02）。"""
        prompt = instruction + "\n\n【文档内容】\n" + text
        messages = [
            {"role": "system", "content": "你是专业的文档分析助手，只根据给定内容作答。"},
            {"role": "user", "content": prompt},
        ]
        result = await self.chat_ex(messages, model=model, max_tokens=max_tokens,
                                    json_mode=json_mode, kind=kind)
        parsed = None
        parse_error = ""
        if json_mode and result.get("content"):
            try:
                parsed = extract_json(result["content"])
            except AIError as exc:
                parse_error = str(exc)[:300]
        result["parsed"] = parsed
        result["parse_error"] = parse_error
        return result

    async def transcribe(self, file_path: str | Path, language: str | None = None,
                         response_format: str | None = "verbose_json",
                         retries: int = 3) -> dict:
        """语音转写：上传音频文件，返回带时间戳的转写结果。"""
        ep = self._endpoint("asr")
        if not ep.model:
            raise AIError("asr 未配置模型名（ai.asr_model）", kind="asr")
        data: dict[str, Any] = {"model": ep.model}
        if response_format:
            data["response_format"] = response_format
        if language:
            data["language"] = language
        path = Path(file_path)
        mime = "audio/mpeg"
        if path.suffix.lower() in (".m4a", ".mp4"):
            mime = "audio/mp4"
        elif path.suffix.lower() == ".wav":
            mime = "audio/wav"

        client = ep.client
        last_exc: AIError | None = None
        for attempt in range(retries):
            try:
                with open(path, "rb") as f:
                    files = {"file": (path.name, f, mime)}
                    resp = await client.post("/audio/transcriptions", data=data, files=files)
            except httpx.HTTPError as exc:
                last_exc = AIError("ASR API 网络错误: " + type(exc).__name__ + ": " + str(exc),
                                   kind="asr")
                if attempt < retries - 1:
                    await asyncio.sleep(2 ** attempt)
                    continue
                raise last_exc
            if 300 <= resp.status_code < 400:
                raise AIError("ASR API 返回重定向 " + str(resp.status_code) + "，已按策略拒绝跟随",
                              status_code=resp.status_code, kind="asr", policy=True)
            if resp.status_code < 300:
                try:
                    return resp.json()
                except ValueError:
                    if resp.text.strip():
                        return {"text": resp.text.strip()}
                    raise AIError("ASR API 返回空响应", status_code=resp.status_code, kind="asr")
            text = resp.text[:500]
            last_exc = AIError("ASR API 返回 " + str(resp.status_code) + ": " + text,
                               status_code=resp.status_code, kind="asr")
            if resp.status_code in (429, 500, 502, 503) and attempt < retries - 1:
                await asyncio.sleep(2 ** attempt)
                continue
            raise last_exc
        raise last_exc if last_exc else AIError("ASR API 请求失败", kind="asr")

    # ---------------- 自检 ----------------

    async def list_models(self, kind: str = "llm") -> list[str]:
        data = await self._get_json(kind, "/models")
        return sorted({str(m.get("id", "")) for m in data.get("data", []) if m.get("id")})

    async def probe(self, kind: str = "llm", model: str | None = None) -> dict:
        """本地能力自检（F07）：只探测**配置选定的模型**，不拿模型列表第一项顶替。

        证据分级：
        - llm：真实生成 + JSON 解析 + 模型身份 + 耗时（verified_capabilities）
        - asr / vision：仅列模型，明确标注 listed_only（不得声称已验证能力）
        """
        result: dict = {"kind": kind, "ok": False, "verified_capabilities": []}
        ep = self.endpoints.get(kind) or self.endpoints["llm"]
        selected = (model or ep.model or "").strip()
        result["model"] = selected
        result["configured_model"] = ep.model
        result["target"] = ep.target.as_dict() if ep.target else None
        result["send_auth"] = bool(ep.target.send_auth) if ep.target else False
        result["config_revision"] = _config_revision(self.cfg)
        if not ep.allowed:
            result["error"] = ep.error
            return result

        started = time.monotonic()
        try:
            models = await self.list_models(kind)
            result["models_count"] = len(models)
            result["models_has_selected"] = (selected in models) if selected else None
            result["models_sample"] = models[:20]
        except AIError as exc:
            result["models_error"] = str(exc)

        if kind != "llm":
            result["capability"] = "listed_only"
            result["note"] = ("该能力当前只验证了模型列表与端点连通；"
                              "未执行推理，不能作为能力验收")
            result["ok"] = bool(result.get("models_count"))
            result["latency_seconds"] = round(time.monotonic() - started, 2)
            return result

        if not selected:
            result["error"] = "未配置文本模型名，无法做生成探测"
            result["latency_seconds"] = round(time.monotonic() - started, 2)
            return result

        text_probe = (
            "【测试素材】01:00:00 主播说今天我们来聊聊显卡；"
            "01:00:03 观众刷屏说想要 8GB 也能跑；"
            "01:00:07 主播笑着说那就从最小的开始试。"
        )
        messages = [
            {"role": "system", "content": "你是字幕分析助手，只输出 JSON。"},
            {"role": "user", "content": (
                "下面是带时间戳的字幕，请找出 1 个值得切片的内容点，只输出 JSON："
                '{"points":[{"start":"01:00:00","end":"01:00:08","title":"15 字内",'
                '"score":8,"quotes":[{"sentence_id":1,"text":"原话","use":"开场"}]}]}'
                "\n\n" + text_probe)},
        ]
        try:
            response = await self.chat_ex(messages, model=selected, max_tokens=256,
                                          json_mode=True, kind=kind)
            result["generated"] = True
            result["latency_seconds"] = round(time.monotonic() - started, 2)
            if response.get("finish_reason") == "length":
                result["error"] = "生成被截断（finish_reason=length）"
                return result
            result["response_model"] = response.get("model")
            parsed = response.get("parsed")
            if parsed is None:
                try:
                    parsed = extract_json(response.get("content") or "")
                except AIError as exc:
                    result["error"] = "生成内容不是可解析 JSON: " + str(exc)[:160]
                    return result
            points = parsed.get("points") if isinstance(parsed, dict) else None
            schema_ok, schema_detail = _validate_probe_points(points)
            result["json_ok"] = schema_ok
            result["schema_detail"] = schema_detail
            if schema_ok:
                first = points[0]
                result["json_sample"] = {
                    "start": first.get("start"), "end": first.get("end"),
                    "title": str(first.get("title") or "")[:40],
                    "score": first.get("score"),
                }
                result["verified_capabilities"] = ["chat_completions", "json_output", "task_schema"]
            # V11：响应里的模型身份必须与选定模型一致（有些本地服务会悄悄换模型）
            response_model = str(response.get("model") or "")
            same_model = _same_model(response_model, selected)
            result["identity_ok"] = same_model
            if not same_model:
                result["error"] = ("响应模型与配置不一致：配置 "
                                   f"{selected!r} / 响应 {response_model!r}")
            result["capability"] = "verified_generation"
            result["ok"] = bool(result.get("json_ok") and same_model)
        except AIError as exc:
            result["error"] = str(exc)
            result["latency_seconds"] = round(time.monotonic() - started, 2)
        return result

def _same_model(a: str, b: str) -> bool:
    """比较模型身份：忽略大小写与 :tag 后缀；任一为空视为无法确认。"""
    left = str(a or "").strip().lower()
    right = str(b or "").strip().lower()
    if not left or not right:
        return False
    if left == right:
        return True
    return left.split(":")[0] == right.split(":")[0]


def _validate_probe_points(points) -> tuple[bool, str]:
    """探测用的最小 schema 校验：必须是数组，且含有 start/end 或 id 与数值分数。"""
    if not isinstance(points, list) or not points:
        return False, "points 不是非空数组"
    for idx, item in enumerate(points):
        if not isinstance(item, dict):
            return False, f"points[{idx}] 不是对象"
        has_time = item.get("start") is not None and item.get("end") is not None
        has_id = item.get("start_id") is not None and item.get("end_id") is not None
        if not (has_time or has_id):
            return False, f"points[{idx}] 缺少 start/end 或 start_id/end_id"
        try:
            score = float(item.get("score"))
        except (TypeError, ValueError):
            return False, f"points[{idx}] 的 score 不是数值"
        if not (0 <= score <= 10):
            return False, f"points[{idx}] 的 score 越界"
    return True, "ok"


def _config_revision(cfg) -> str:
    """探测结果绑定的配置版本：设置变化后旧结论自动失效（F07）。"""
    try:
        from ..config import config_fingerprint
        return config_fingerprint(cfg)
    except Exception:  # noqa: BLE001
        return ""


def extract_json(text: str) -> dict:
    """从模型输出中提取 JSON（支持对象与数组根，多个 JSON 时取第一个合法项）。"""
    text = strip_reasoning(text or "").strip()
    text = _FENCE_RE.sub("", text).strip()
    try:
        obj = json.loads(text)
        return obj if isinstance(obj, dict) else {"items": obj}
    except Exception:  # noqa: BLE001
        pass
    decoder = json.JSONDecoder()
    for m in re.finditer(r"[\[{]", text):
        try:
            obj, _ = decoder.raw_decode(text[m.start():])
        except Exception:  # noqa: BLE001
            continue
        return obj if isinstance(obj, dict) else {"items": obj}
    raise AIError("无法从模型输出中解析 JSON: " + text[:300])
