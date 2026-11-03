"""严格本地推理边界（ADR-0007 / ADR-0008）。

只做三件事，其余模块都必须经过它：
1. 判定目标地址是否允许（strict_local 下只接受明确的本机回环地址）；
2. 决定这次请求要不要携带 Authorization（本地无认证必须显式表达“不发送密钥”）；
3. 给出 httpx 客户端的传输层约束（禁止跟随重定向、严格模式下忽略系统代理）。

刻意不做的事情：
- 不解析 DNS 后放行（域名解析结果可能被劫持，strict_local 只认字面回环地址）；
- 不做“失败后尝试云端”的兜底——严格本地失败就是失败。
"""
from __future__ import annotations

import ipaddress
from dataclasses import dataclass
from urllib.parse import urlsplit

LOOPBACK_NAMES = {"localhost", "localhost.localdomain", "ip6-localhost"}
ALLOWED_SCHEMES = {"http", "https"}
AUTH_MODES = {"inherit", "none", "bearer"}
KNOWN_MODES = {"strict_local", "allow_remote"}


class PolicyViolation(RuntimeError):
    """请求目标违反推理边界策略。"""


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


def is_loopback_host(host: str) -> bool:
    """判断主机名/地址是否为本机回环。

    只认字面量：localhost 系列名称、127.0.0.0/8、::1。
    不接受 0.0.0.0、局域网地址、以及需要 DNS 解析的任意域名。
    """
    host = (host or "").strip().lower().rstrip(".")
    if not host:
        return False
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    if host in LOOPBACK_NAMES:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


@dataclass(frozen=True)
class Target:
    """一次推理请求的最终目标（已钉死，不再二次继承）。"""

    kind: str
    base_url: str
    host: str
    port: int | None
    loopback: bool
    send_auth: bool
    auth_reason: str

    def as_dict(self) -> dict:
        return {
            "kind": self.kind,
            "base_url": self.base_url,
            "host": self.host,
            "port": self.port,
            "loopback": self.loopback,
            "send_auth": self.send_auth,
            "auth_reason": self.auth_reason,
        }


class InferencePolicy:
    """由配置驱动的推理边界策略。"""

    def __init__(self, cfg, *, mode: str | None = None):
        self.cfg = cfg
        raw_mode = str(mode or _cfg_get(cfg, "inference.mode", "strict_local") or "strict_local")
        self.mode = raw_mode.strip()
        # F04：未知模式必须拒绝（旧实现把 strict_lcoal 这类拼写错误当成"允许远端"）
        if self.mode not in KNOWN_MODES:
            raise PolicyViolation(
                f"未知的 inference.mode: {raw_mode!r}，只接受 {sorted(KNOWN_MODES)}；"
                "拼写错误不会自动退化为允许远端")
        self.strict = self.mode == "strict_local"
        self.use_system_proxy = not self.strict
        self.follow_redirects = False  # 任何模式下都不跟随重定向（防借重定向绕过边界）

    def parse(self, url: str, kind: str = "") -> Target:
        """解析并校验目标地址；违反策略抛 PolicyViolation。"""
        raw = (url or "").strip()
        if not raw:
            raise PolicyViolation(f"{kind or '接口'}地址为空")
        parts = urlsplit(raw)
        if parts.scheme.lower() not in ALLOWED_SCHEMES:
            raise PolicyViolation(
                f"{kind or '接口'}地址 {raw!r} 的协议不受支持，只允许 http/https")
        if parts.username or parts.password:
            raise PolicyViolation(f"{kind or '接口'}地址不能内嵌用户名/密码")
        try:
            host = parts.hostname or ""
        except ValueError as exc:
            raise PolicyViolation(f"{kind or '接口'}地址解析失败: {exc}") from exc
        loopback = is_loopback_host(host)
        if self.strict and not loopback:
            raise PolicyViolation(
                f"严格本地模式禁止访问 {host or raw!r}：只允许本机回环地址"
                "（127.0.0.1 / localhost / ::1）。要显式改回云端请设置 "
                "inference.mode: allow_remote")
        return Target(
            kind=kind,
            base_url=raw.rstrip("/"),
            host=host,
            port=parts.port,
            loopback=loopback,
            send_auth=False,
            auth_reason="",
        )

    def check_url(self, url: str, kind: str = "") -> None:
        self.parse(url, kind)

    def resolve_target(self, kind: str, base_url: str, endpoint_key: str,
                       endpoint_auth: str, global_key: str, global_auth: str) -> Target:
        """钉死目标与认证：返回最终是否发送 Authorization 及原因。

        规则（与 README「本地无认证」一节一致）：
        - auth_mode=none        → 不发送，无论本地还是全局配了什么密钥；
        - auth_mode=bearer      → 发送“端点密钥 > 全局密钥”；
        - auth_mode=inherit（默认）
            · 端点自己有密钥         → 用端点密钥；
            · strict_local + 回环目标 → 不发送（不把云端密钥带给本地服务）；
            · 其余                   → 用全局密钥。
        """
        target = self.parse(base_url, kind)
        mode = (endpoint_auth or "").strip().lower() or (global_auth or "").strip().lower() or "inherit"
        key = (endpoint_key or "").strip()
        gkey = (global_key or "").strip()
        if mode not in AUTH_MODES:
            raise PolicyViolation(f"{kind} 的 auth_mode 取值非法: {mode!r}")
        if mode == "none":
            return _with_auth(target, False, "auth_mode=none：显式不发送 Authorization")
        if mode == "bearer":
            if key:
                return _with_auth(target, True, "auth_mode=bearer：使用端点专用密钥")
            if not self.strict and gkey:
                return _with_auth(target, True, "auth_mode=bearer：allow_remote 下回退全局密钥")
            # 严格本地的 bearer 只接受端点专用凭据，绝不拿云端密钥补齐（F04）
            return _with_auth(target, False,
                              "auth_mode=bearer 但未配置端点专用密钥（严格本地不回退全局密钥）")
        if key:
            return _with_auth(target, True, "inherit：使用端点专用密钥")
        if self.strict and target.loopback:
            return _with_auth(target, False, "inherit：严格本地 + 回环目标，不继承云端密钥")
        if gkey:
            return _with_auth(target, True, "inherit：使用全局密钥")
        return _with_auth(target, False, "inherit 但没有可用密钥")

    def http_kwargs(self) -> dict:
        """httpx.AsyncClient 的边界参数。"""
        return {
            "follow_redirects": self.follow_redirects,
            "trust_env": not self.strict,  # 严格本地时不读 HTTP(S)_PROXY / NO_PROXY
            "max_redirects": 0,
        }

    def describe(self) -> dict:
        """给设置页/诊断用的边界说明（不含密钥）。"""
        ai = _cfg_get(self.cfg, "ai", {}) or {}
        global_key = str(_cfg_get(ai, "api_key", "") or "")
        global_auth = str(_cfg_get(ai, "auth_mode", "inherit") or "inherit")
        known = ["llm", "vision", "asr"]
        endpoints = _cfg_get(ai, "endpoints", {}) or {}
        for key in endpoints:
            if key not in known:
                known.append(key)
        out = []
        for kind in known:
            ep = endpoints.get(kind) if isinstance(endpoints.get(kind), dict) else {}
            ep = ep or {}
            base = str(ep.get("base_url") or "").strip() or str(_cfg_get(ai, "base_url", "") or "")
            if not base:
                continue
            try:
                target = self.resolve_target(
                    kind, base,
                    str(ep.get("api_key") or ""),
                    str(ep.get("auth_mode") or ""),
                    global_key, global_auth,
                )
                info = target.as_dict()
                info["allowed"] = True
            except PolicyViolation as exc:
                info = {"kind": kind, "base_url": base, "allowed": False, "detail": str(exc)}
            out.append(info)
        return {
            "mode": self.mode,
            "strict_local": self.strict,
            "follow_redirects": self.follow_redirects,
            "use_system_proxy": self.use_system_proxy,
            "targets": out,
        }


def _with_auth(target: Target, send: bool, reason: str) -> Target:
    return Target(
        kind=target.kind,
        base_url=target.base_url,
        host=target.host,
        port=target.port,
        loopback=target.loopback,
        send_auth=send,
        auth_reason=reason,
    )
