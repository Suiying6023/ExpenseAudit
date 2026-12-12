"""OpenAI 兼容 LLM 客户端（离线保护、本地回放缓存与故障分级熔断）。

- 默认关闭真实网络请求：未设置 `EXPENSE_AUDIT_ALLOW_LIVE_LLM=1` 且未注入 `transport` 时抛
  `LiveLLMDisabledError`，避免测试或离线脚本误耗额度。
- 区分调用方错误与上游通道故障：
  - `400 / 403 / 404 / 413 / 422` 抛 `LLMRequestError`，直接返回，不计入熔断计数；
  - `401 / 402` 抛 `LLMChannelAuthError`，立即打开熔断器；
  - `429 / 5xx / 超时` 抛 `LLMUpstreamError`，带抖动退避重试，连续失败达阈值后熔断降级。
- 支持 JSONL 确定性回放缓存，以及从环境变量或 Windows 凭据管理器读取密钥。
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import hashlib
import json
import os
import random
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

DEFAULT_BASE_URL = "https://api.openai.com/v1"
DEFAULT_MODEL = "muse"
WINCRED_TARGET = os.environ.get("EXPENSE_AUDIT_WINCRED_TARGET", "")
BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


class LLMError(RuntimeError):
    """LLM 客户端基础异常。"""


class LiveLLMDisabledError(LLMError):
    """未开启 EXPENSE_AUDIT_ALLOW_LIVE_LLM=1 时拦截真实网络请求。"""


class LLMRequestError(LLMError):
    """请求级 4xx 错误（脏输入/schema 错误），不触发上游通道熔断。"""

    def __init__(self, status_code: int, message: str):
        super().__init__(f"HTTP {status_code}: {message}")
        self.status_code = status_code


class LLMChannelAuthError(LLMError):
    """通道鉴权或额度错误（401/402），立即触发熔断。"""

    def __init__(self, status_code: int, message: str):
        super().__init__(f"HTTP {status_code}: {message}")
        self.status_code = status_code


class LLMUpstreamError(LLMError):
    """上游瞬态错误或 120s 网关超时（429/5xx/Timeout），可重试并计入熔断计数。"""


class CircuitBreakerOpenError(LLMUpstreamError):
    """上游通道处于熔断开启状态，快速失败以便业务层降级转人工。"""


def read_wincred_utf8(target: str | None = None) -> str | None:
    """从 Windows 凭据管理器读取 UTF-8 编码密钥（仅在 Windows 且未传环境变量时兜底）。"""
    target = WINCRED_TARGET if target is None else target
    if not target or os.name != "nt":
        return None

    class _CREDENTIAL(ctypes.Structure):
        _fields_ = [
            ("Flags", wintypes.DWORD),
            ("Type", wintypes.DWORD),
            ("TargetName", wintypes.LPWSTR),
            ("Comment", wintypes.LPWSTR),
            ("LastWritten", wintypes.FILETIME),
            ("CredentialBlobSize", wintypes.DWORD),
            ("CredentialBlob", ctypes.POINTER(ctypes.c_char)),
            ("Persist", wintypes.DWORD),
            ("AttributeCount", wintypes.DWORD),
            ("Attributes", ctypes.c_void_p),
            ("TargetAlias", wintypes.LPWSTR),
            ("UserName", wintypes.LPWSTR),
        ]

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    pcred = ctypes.POINTER(_CREDENTIAL)()
    # CRED_TYPE_GENERIC = 1
    if not advapi32.CredReadW(target, 1, 0, ctypes.byref(pcred)):
        return None
    try:
        cred = pcred.contents
        raw = ctypes.string_at(cred.CredentialBlob, cred.CredentialBlobSize)
        return raw.decode("utf-8").strip()
    finally:
        advapi32.CredFree(pcred)


def make_cache_key(payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass
class JsonlReplayCache:
    """确定性 JSONL 回放缓存：相同请求只落盘一次，离线评测可 100% 复现。"""

    path: Path
    _mem: dict[str, dict[str, Any]] = field(default_factory=dict, init=False)

    def __post_init__(self) -> None:
        if self.path.exists():
            for line in self.path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                row = json.loads(line)
                self._mem[row["cache_key"]] = row["response"]

    def get(self, key: str) -> dict[str, Any] | None:
        return self._mem.get(key)

    def put(self, key: str, request_payload: dict[str, Any], response: dict[str, Any]) -> None:
        self._mem[key] = response
        self.path.parent.mkdir(parents=True, exist_ok=True)
        record = {
            "cache_key": key,
            "model": request_payload.get("model"),
            "response": response,
        }
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")


@dataclass
class CircuitBreaker:
    """轻量通道熔断器：只统计上游故障与鉴权失败，忽略请求级 400/422。"""

    failure_threshold: int = 3
    cooldown_seconds: float = 60.0
    consecutive_failures: int = 0
    opened_until: float = 0.0

    def check(self, now: float | None = None) -> None:
        ts = time.monotonic() if now is None else now
        if ts < self.opened_until:
            raise CircuitBreakerOpenError(
                f"LLM 通道熔断开启中（剩余 {self.opened_until - ts:.1f}s），请降级转人工复核"
            )

    def record_success(self) -> None:
        self.consecutive_failures = 0
        self.opened_until = 0.0

    def record_upstream_failure(self, *, immediate: bool = False, now: float | None = None) -> None:
        ts = time.monotonic() if now is None else now
        self.consecutive_failures += 1
        if immediate or self.consecutive_failures >= self.failure_threshold:
            self.opened_until = ts + self.cooldown_seconds


TransportFn = Callable[[dict[str, Any]], dict[str, Any]]


def create_optional_llm_client() -> ResilientLLMClient | None:
    """按现有环境配置创建客户端；离线或缺少凭据时返回 None。"""
    if os.environ.get("EXPENSE_AUDIT_ALLOW_LIVE_LLM", "0").strip() != "1":
        return None
    client = ResilientLLMClient()
    try:
        client._resolve_api_key()
    except LLMChannelAuthError:
        return None
    return client


class ResilientLLMClient:
    """支持离线 Mock、JSONL 回放缓存、故障分类与有界重试的聊天补全客户端。"""

    def __init__(
        self,
        *,
        base_url: str | None = None,
        api_key: str | None = None,
        model: str = DEFAULT_MODEL,
        timeout_seconds: float = 90.0,
        max_retries: int = 2,
        backoff_base_seconds: float = 0.5,
        cache_path: str | Path | None = None,
        transport: TransportFn | None = None,
        allow_live: bool | None = None,
        circuit_breaker: CircuitBreaker | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.base_url = (
            base_url
            or os.environ.get("EXPENSE_AUDIT_BASE_URL")
            or os.environ.get("OPENAI_BASE_URL")
            or DEFAULT_BASE_URL
        ).rstrip("/")
        self.model = os.environ.get("EXPENSE_AUDIT_MODEL") or model
        self._explicit_api_key = api_key
        self.timeout_seconds = timeout_seconds
        self.max_retries = max_retries
        self.backoff_base_seconds = backoff_base_seconds
        self.cache = JsonlReplayCache(Path(cache_path)) if cache_path else None
        self.transport = transport
        self._allow_live = allow_live
        self.breaker = circuit_breaker or CircuitBreaker()
        self._sleep = sleep_fn

    @property
    def live_allowed(self) -> bool:
        if self._allow_live is not None:
            return self._allow_live
        return os.environ.get("EXPENSE_AUDIT_ALLOW_LIVE_LLM", "0").strip() == "1"

    def _resolve_api_key(self) -> str:
        key = (
            self._explicit_api_key
            or os.environ.get("EXPENSE_AUDIT_API_KEY")
            or os.environ.get("OPENAI_API_KEY")
            or read_wincred_utf8()
        )
        if not key:
            raise LLMChannelAuthError(401, "未找到 API Key（环境变量或 Windows 凭据管理器均为空）")
        return key

    def chat_completions(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | dict[str, Any] | None = None,
        temperature: float = 0.0,
        response_format: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
        }
        if tools:
            payload["tools"] = tools
        if tool_choice is not None:
            payload["tool_choice"] = tool_choice
        if response_format is not None:
            payload["response_format"] = response_format

        cache_key = make_cache_key(payload)
        if self.cache is not None:
            cached = self.cache.get(cache_key)
            if cached is not None:
                return cached

        self.breaker.check()

        # 离线保护：若无自定义 Mock transport 且未显式解锁真实调用，立即阻断
        if self.transport is None and not self.live_allowed:
            raise LiveLLMDisabledError(
                "当前处于离线配额保护模式（EXPENSE_AUDIT_ALLOW_LIVE_LLM != 1），且未命中本地缓存或注入 MockTransport。"
            )

        last_err: Exception | None = None
        for attempt in range(self.max_retries + 1):
            try:
                resp = (
                    self.transport(payload)
                    if self.transport is not None
                    else self._http_post(payload)
                )
                self.breaker.record_success()
                if self.cache is not None:
                    self.cache.put(cache_key, payload, resp)
                return resp
            except LLMRequestError:
                # 请求级 400/422：不重试、不污染熔断器
                raise
            except LLMChannelAuthError:
                # 401/402：立即熔断，不盲目重试
                self.breaker.record_upstream_failure(immediate=True)
                raise
            except LLMUpstreamError as exc:
                last_err = exc
                self.breaker.record_upstream_failure(immediate=False)
                if attempt >= self.max_retries:
                    break
                # 若本次失败已触发熔断阈值，立即终止重试快速降级
                self.breaker.check()
                delay = self.backoff_base_seconds * (2**attempt) * (0.8 + 0.4 * random.random())
                self._sleep(delay)

        assert last_err is not None
        raise last_err

    def _http_post(self, payload: dict[str, Any]) -> dict[str, Any]:
        api_key = self._resolve_api_key()
        url = f"{self.base_url}/chat/completions"
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=body,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {api_key}",
                "User-Agent": BROWSER_USER_AGENT,
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_seconds) as resp:
                raw = resp.read().decode("utf-8")
                return json.loads(raw)
        except urllib.error.HTTPError as e:
            detail = ""
            try:
                detail = e.read().decode("utf-8", errors="replace")[:400]
            except Exception:
                detail = str(e)
            if e.code in (401, 402):
                raise LLMChannelAuthError(e.code, detail) from None
            if e.code in (400, 403, 404, 413, 422):
                # 注：Cloudflare 1010 返回 403，属于请求头/WAF 拒绝，不应当成普通重试打爆上游
                raise LLMRequestError(e.code, detail) from None
            raise LLMUpstreamError(f"HTTP {e.code}: {detail}") from None
        except (TimeoutError, urllib.error.URLError, json.JSONDecodeError) as e:
            raise LLMUpstreamError(f"上游网络或流式截断异常: {e}") from None
