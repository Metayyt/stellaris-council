"""Provider-neutral LLM client using only Python stdlib (urllib.request).

Supported native presets (zero third-party dependencies):
  - Google Gemini (native ``generateContent`` REST + sanitized function calling)
  - OpenAI GPT (``https://api.openai.com/v1``)
  - DeepSeek (``https://api.deepseek.com/v1``)
  - Qwen / DashScope (``https://dashscope.aliyuncs.com/compatible-mode/v1``)
  - OpenRouter (``https://openrouter.ai/api/v1``)
  - Local Ollama (``http://127.0.0.1:11434/v1``)
  - Custom OpenAI-compatible endpoint

License note: This repository is ``MIT + NO CLAUDE``. Do not add Anthropic or
Claude SDK calls, presets, or defaults here.
"""

from __future__ import annotations

import json
import os
import socket
import stat
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

CONFIG_PATH = Path.home() / ".config" / "stellaris-council" / "llm_config.json"

PROVIDER_PRESETS: Dict[str, Dict[str, Any]] = {
    "gemini": {
        "id": "gemini",
        "label": "Google Gemini",
        "provider": "gemini",
        "base_url": "https://generativelanguage.googleapis.com/v1beta",
        "default_model": "gemini-2.5-flash",
        "models": ["gemini-2.5-flash", "gemini-2.5-pro", "gemini-2.0-flash"],
        "needs_key": True,
        "key_placeholder": "AIza...",
        "doc_hint": "填入 Google AI Studio API Key 即可原生使用",
    },
    "openai": {
        "id": "openai",
        "label": "OpenAI GPT",
        "provider": "openai_compatible",
        "base_url": "https://api.openai.com/v1",
        "default_model": "gpt-4.1-mini",
        "models": ["gpt-4.1", "gpt-4.1-mini", "gpt-4o", "gpt-4o-mini", "o4-mini"],
        "needs_key": True,
        "key_placeholder": "sk-...",
        "doc_hint": "填入 OpenAI Platform API Key 即可使用",
    },
    "deepseek": {
        "id": "deepseek",
        "label": "DeepSeek",
        "provider": "openai_compatible",
        "base_url": "https://api.deepseek.com/v1",
        "default_model": "deepseek-chat",
        "models": ["deepseek-chat", "deepseek-reasoner"],
        "needs_key": True,
        "key_placeholder": "sk-...",
        "doc_hint": "填入 DeepSeek 开放平台 API Key 即可使用",
    },
    "qwen": {
        "id": "qwen",
        "label": "通义千问 Qwen",
        "provider": "openai_compatible",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "default_model": "qwen-plus",
        "models": ["qwen-plus", "qwen-max", "qwen-turbo"],
        "needs_key": True,
        "key_placeholder": "sk-...",
        "doc_hint": "填入阿里云百炼 DashScope API Key 即可使用",
    },
    "openrouter": {
        "id": "openrouter",
        "label": "OpenRouter",
        "provider": "openai_compatible",
        "base_url": "https://openrouter.ai/api/v1",
        "default_model": "google/gemini-2.5-flash",
        "models": [
            "google/gemini-2.5-flash",
            "openai/gpt-4.1-mini",
            "deepseek/deepseek-chat-v3-0324",
        ],
        "needs_key": True,
        "key_placeholder": "sk-or-...",
        "doc_hint": "单一 Key 统一访问多家模型",
    },
    "ollama": {
        "id": "ollama",
        "label": "本地 Ollama",
        "provider": "openai_compatible",
        "base_url": "http://127.0.0.1:11434/v1",
        "default_model": "qwen2.5:14b",
        "models": ["qwen2.5:14b", "deepseek-r1:14b", "llama3.1:8b"],
        "needs_key": False,
        "key_placeholder": "无需 Key",
        "doc_hint": "确保本机 Ollama 服务运行在 11434 端口",
    },
    "custom": {
        "id": "custom",
        "label": "自定义兼容",
        "provider": "openai_compatible",
        "base_url": "",
        "default_model": "",
        "models": [],
        "needs_key": False,
        "key_placeholder": "可选",
        "doc_hint": "兼容任意 OpenAI Chat Completions 端点",
    },
}


def list_presets() -> List[Dict[str, Any]]:
    return [dict(v) for v in PROVIDER_PRESETS.values()]


def _infer_preset(provider: str, base_url: str) -> str:
    low = (base_url or "").lower()
    if provider == "gemini" or "generativelanguage.googleapis.com" in low:
        return "gemini"
    if "api.openai.com" in low:
        return "openai"
    if "api.deepseek.com" in low:
        return "deepseek"
    if "dashscope.aliyuncs.com" in low:
        return "qwen"
    if "openrouter.ai" in low:
        return "openrouter"
    if "11434" in low or "localhost" in low or "127.0.0.1" in low:
        return "ollama"
    return "custom"


def _is_reasoning_model(model: str) -> bool:
    low = (model or "").lower()
    return (
        low.startswith("o1")
        or low.startswith("o3")
        or low.startswith("o4")
        or "deepseek-reasoner" in low
    )


def _gemini_supports_include_thoughts(model_name: str) -> bool:
    """Return True for Gemini models supporting ``thinkingConfig.includeThoughts``."""
    low = (model_name or "").lower()
    if low.startswith("models/"):
        low = low[len("models/") :]
    if any(tok in low for tok in ("thinking", "reason", "2.5", "gemini-3", "gemini-4")):
        return True
    if any(tok in low for tok in ("1.0", "1.5", "gemini-2.0", "gemini-pro")):
        return False
    return False


class _ThinkTagStreamParser:
    """Incremental parser splitting inline ``<think>...</think>`` tags from text chunks."""

    _OPEN = "<think>"
    _CLOSE = "</think>"

    def __init__(self) -> None:
        self._buf = ""
        self._in_think = False

    def feed(self, chunk: str) -> List[Tuple[str, str]]:
        if not chunk:
            return []
        self._buf += chunk
        out: List[Tuple[str, str]] = []
        while self._buf:
            tag = self._CLOSE if self._in_think else self._OPEN
            kind = "thinking_delta" if self._in_think else "content_delta"
            idx = self._buf.find(tag)
            if idx != -1:
                if idx > 0:
                    out.append((kind, self._buf[:idx]))
                self._buf = self._buf[idx + len(tag) :]
                self._in_think = not self._in_think
                continue
            # Hold back any suffix that could be a prefix of the next tag.
            keep = 0
            max_check = min(len(tag) - 1, len(self._buf))
            for k in range(max_check, 0, -1):
                if self._buf.endswith(tag[:k]):
                    keep = k
                    break
            emit_len = len(self._buf) - keep
            if emit_len > 0:
                out.append((kind, self._buf[:emit_len]))
                self._buf = self._buf[emit_len:]
            break
        return out

    def finalize(self) -> List[Tuple[str, str]]:
        if not self._buf:
            return []
        kind = "thinking_delta" if self._in_think else "content_delta"
        rem = self._buf
        self._buf = ""
        return [(kind, rem)]


def _split_think_tags(text: str) -> Tuple[str, str]:
    """Extract ``<think>...</think>`` blocks from a complete string -> ``(thinking, content)``."""
    if not text or "<think>" not in text:
        return "", text
    parser = _ThinkTagStreamParser()
    events = parser.feed(text) + parser.finalize()
    thinks = [t for k, t in events if k == "thinking_delta"]
    contents = [t for k, t in events if k == "content_delta"]
    return "".join(thinks).strip(), "".join(contents).strip()


def _sanitize_schema_for_gemini(schema: Any) -> Any:
    """Recursively strip JSON Schema fields rejected by Gemini ``functionDeclarations``."""
    if isinstance(schema, list):
        return [_sanitize_schema_for_gemini(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    cleaned: Dict[str, Any] = {}
    for k, v in schema.items():
        if k in ("additionalProperties", "$schema", "default", "title"):
            continue
        if k == "properties" and isinstance(v, dict):
            cleaned[k] = {pk: _sanitize_schema_for_gemini(pv) for pk, pv in v.items()}
        elif k == "items":
            cleaned[k] = _sanitize_schema_for_gemini(v)
        elif k == "type" and isinstance(v, str):
            cleaned[k] = v.upper()
        else:
            cleaned[k] = _sanitize_schema_for_gemini(v)
    return cleaned


def _friendly_error_hint(err_msg: str, http_code: Optional[int] = None) -> str:
    low = (err_msg or "").lower()
    if http_code == 401 or "unauthorized" in low or "invalid_api_key" in low or "api_key_invalid" in low:
        return "API Key 无效或未授权，请重新检查粘贴的 Key 是否完整且无多余空格。"
    if http_code == 403 or "forbidden" in low or "permission" in low:
        return "当前 Key 无权访问该模型，或所在地区/账户余额受限。"
    if http_code == 404 or "not found" in low or "model_not_found" in low:
        return "接口路径或模型名不存在，请核对 Base URL 或点击「刷新模型列表」选择有效模型。"
    if http_code == 429 or "rate limit" in low or "quota" in low:
        return "触发频率限制或额度不足，请稍后重试或检查账户配额。"
    if "timed out" in low or "timeout" in low:
        return "请求超时，请检查网络连接或本地代理设置。"
    if "nodename nor servname" in low or "name or service not known" in low or "connection refused" in low:
        return "无法连接到服务器地址，请检查 Base URL、代理或本地 Ollama 是否已启动。"
    if "ssl" in low or "certificate" in low:
        return "TLS/SSL 证书校验失败，请检查系统时间或网络代理证书。"
    if "thought_signature" in low or "thoughtsignature" in low:
        return "Gemini 思考模型要求工具调用原样回传 thoughtSignature；请更新并清空当前异常对话后重试。"
    return "请核对 Provider、Base URL、Model 与 API Key 后重试。"


def _mask_key(key: str) -> str:
    if not key:
        return ""
    if len(key) <= 10:
        return "***"
    return f"{key[:4]}…{key[-3:]}"


@dataclass
class LLMConfig:
    provider: str = "openai_compatible"  # "openai_compatible" | "gemini"
    base_url: str = "https://api.deepseek.com/v1"
    api_key: str = ""
    model: str = "deepseek-chat"
    timeout: float = 60.0
    preset: str = "deepseek"
    saved_keys: Dict[str, str] = field(default_factory=dict)

    def is_configured(self) -> bool:
        if self.provider == "openai_compatible" and (
            "127.0.0.1" in self.base_url or "localhost" in self.base_url
        ):
            return bool(self.model and self.base_url)
        return bool(self.api_key and self.model and self.base_url)

    def public_dict(self) -> Dict[str, Any]:
        preset_id = self.preset or _infer_preset(self.provider, self.base_url)
        masked_saved = {k: _mask_key(v) for k, v in (self.saved_keys or {}).items() if v}
        return {
            "preset": preset_id,
            "provider": self.provider,
            "base_url": self.base_url,
            "model": self.model,
            "api_key_set": bool(self.api_key),
            "api_key_masked": _mask_key(self.api_key),
            "saved_key_presets": sorted(masked_saved.keys()),
            "saved_key_masks": masked_saved,
            "configured": self.is_configured(),
        }


def load_llm_config() -> LLMConfig:
    cfg = LLMConfig()
    if CONFIG_PATH.exists():
        try:
            data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            cfg.provider = str(data.get("provider") or cfg.provider)
            cfg.base_url = str(data.get("base_url") or cfg.base_url)
            cfg.api_key = str(data.get("api_key") or "")
            cfg.model = str(data.get("model") or cfg.model)
            cfg.preset = str(data.get("preset") or _infer_preset(cfg.provider, cfg.base_url))
            raw_keys = data.get("saved_keys")
            if isinstance(raw_keys, dict):
                cfg.saved_keys = {str(k): str(v) for k, v in raw_keys.items() if v}
            if cfg.api_key and cfg.preset and cfg.preset not in cfg.saved_keys:
                cfg.saved_keys[cfg.preset] = cfg.api_key
        except Exception:
            pass

    env_provider = os.environ.get("STELLARIS_LLM_PROVIDER")
    env_base = os.environ.get("STELLARIS_LLM_BASE_URL")
    env_key = os.environ.get("STELLARIS_LLM_API_KEY")
    env_model = os.environ.get("STELLARIS_LLM_MODEL")
    if env_provider:
        cfg.provider = env_provider
    if env_base:
        cfg.base_url = env_base
    if env_key:
        cfg.api_key = env_key
    if env_model:
        cfg.model = env_model
    if env_provider or env_base:
        cfg.preset = _infer_preset(cfg.provider, cfg.base_url)

    if not cfg.api_key:
        if os.environ.get("DEEPSEEK_API_KEY"):
            cfg.preset = "deepseek"
            cfg.provider = "openai_compatible"
            cfg.base_url = env_base or "https://api.deepseek.com/v1"
            cfg.api_key = os.environ["DEEPSEEK_API_KEY"]
            cfg.model = env_model or "deepseek-chat"
        elif os.environ.get("OPENAI_API_KEY"):
            cfg.preset = "openai"
            cfg.provider = "openai_compatible"
            cfg.base_url = env_base or "https://api.openai.com/v1"
            cfg.api_key = os.environ["OPENAI_API_KEY"]
            cfg.model = env_model or "gpt-4.1-mini"
        elif os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY"):
            cfg.preset = "gemini"
            cfg.provider = "gemini"
            cfg.base_url = env_base or "https://generativelanguage.googleapis.com/v1beta"
            cfg.api_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or ""
            cfg.model = env_model or "gemini-2.5-flash"

    return cfg


def save_llm_config(cfg: LLMConfig) -> None:
    preset_id = cfg.preset or _infer_preset(cfg.provider, cfg.base_url)
    cfg.preset = preset_id
    saved_keys = dict(cfg.saved_keys or {})
    if cfg.api_key:
        saved_keys[preset_id] = cfg.api_key
    cfg.saved_keys = saved_keys

    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(
        json.dumps(
            {
                "preset": cfg.preset,
                "provider": cfg.provider,
                "base_url": cfg.base_url,
                "api_key": cfg.api_key,
                "model": cfg.model,
                "saved_keys": saved_keys,
            },
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    try:
        os.chmod(CONFIG_PATH, stat.S_IRUSR | stat.S_IWUSR)
    except OSError:
        pass


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: Dict[str, Any] = field(default_factory=dict)
    thought_signature: str = ""
    provider_call_id: str = ""


@dataclass
class LLMResponse:
    content: str = ""
    tool_calls: List[ToolCall] = field(default_factory=list)
    raw_message: Dict[str, Any] = field(default_factory=dict)
    thinking: str = ""


class LLMClient:
    def __init__(self, config: Optional[LLMConfig] = None) -> None:
        self.config = config or load_llm_config()

    def chat(
        self,
        messages: List[Dict[str, Any]],
        tools: Optional[List[Dict[str, Any]]] = None,
        max_tokens: Optional[int] = None,
    ) -> LLMResponse:
        if self.config.provider == "gemini":
            return self._chat_gemini(messages, tools, max_tokens=max_tokens)
        return self._chat_openai_compatible(messages, tools, max_tokens=max_tokens)

    def chat_stream(
        self,
        messages: List[Dict[str, Any]],
        tools: Optional[List[Dict[str, Any]]] = None,
        max_tokens: Optional[int] = None,
    ) -> Iterator[Dict[str, Any]]:
        """Yield typed streaming events: ``thinking_delta``, ``content_delta``, final ``response``."""
        if self.config.provider == "gemini":
            yield from self._chat_gemini_stream(messages, tools, max_tokens=max_tokens)
        else:
            yield from self._chat_openai_compatible_stream(messages, tools, max_tokens=max_tokens)

    def test_connection(self, timeout: float = 15.0) -> Dict[str, Any]:
        """Run a lightweight live connectivity & auth check against the configured model."""
        cfg = self.config
        if not cfg.is_configured():
            return {
                "ok": False,
                "latency_ms": 0,
                "preset": cfg.preset,
                "provider": cfg.provider,
                "model": cfg.model,
                "reply_preview": "",
                "error": "尚未填写完整的 API Key 或模型名称。",
                "hint": "请在对应提供商卡片中填入 API Key 并确认模型名后重试。",
            }

        prev_timeout = cfg.timeout
        cfg.timeout = timeout
        t0 = time.monotonic()
        try:
            resp = self.chat(
                [{"role": "user", "content": "请仅回复 OK"}],
                tools=None,
                max_tokens=16,
            )
            ms = int((time.monotonic() - t0) * 1000)
            preview = (resp.content or "").strip()[:80] or "(empty response)"
            return {
                "ok": True,
                "latency_ms": ms,
                "preset": cfg.preset,
                "provider": cfg.provider,
                "model": cfg.model,
                "reply_preview": preview,
                "error": "",
                "hint": "",
            }
        except urllib.error.HTTPError as exc:
            ms = int((time.monotonic() - t0) * 1000)
            msg = str(exc)
            return {
                "ok": False,
                "latency_ms": ms,
                "preset": cfg.preset,
                "provider": cfg.provider,
                "model": cfg.model,
                "reply_preview": "",
                "error": msg[:300],
                "hint": _friendly_error_hint(msg, exc.code),
            }
        except Exception as exc:
            ms = int((time.monotonic() - t0) * 1000)
            msg = str(exc)
            code: Optional[int] = None
            for cand in (401, 403, 404, 429):
                if f"HTTP {cand}" in msg:
                    code = cand
                    break
            return {
                "ok": False,
                "latency_ms": ms,
                "preset": cfg.preset,
                "provider": cfg.provider,
                "model": cfg.model,
                "reply_preview": "",
                "error": msg[:300],
                "hint": _friendly_error_hint(msg, code),
            }
        finally:
            cfg.timeout = prev_timeout

    def list_models(self, timeout: float = 12.0) -> Dict[str, Any]:
        """Fetch live available models from OpenAI-compatible ``/models`` or Gemini REST."""
        cfg = self.config
        if not cfg.base_url:
            return {"ok": False, "models": [], "error": "Base URL 为空"}
        if cfg.provider == "gemini":
            base = cfg.base_url.rstrip("/")
            if not base.endswith("/v1beta") and not base.endswith("/v1"):
                base = base + "/v1beta"
            url = f"{base}/models?key={cfg.api_key}"
            req = urllib.request.Request(url, method="GET")
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    data = json.loads(resp.read().decode("utf-8", errors="replace"))
                models = []
                for m in data.get("models") or []:
                    methods = m.get("supportedGenerationMethods") or []
                    if methods and "generateContent" not in methods:
                        continue
                    name = str(m.get("name") or "")
                    if name.startswith("models/"):
                        name = name[len("models/") :]
                    if name:
                        models.append(name)
                return {"ok": True, "models": sorted(set(models))}
            except Exception as exc:
                return {"ok": False, "models": [], "error": str(exc)[:300]}

        url = cfg.base_url.rstrip("/") + "/models"
        headers = {"Accept": "application/json"}
        if cfg.api_key:
            headers["Authorization"] = f"Bearer {cfg.api_key}"
        req = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
            models = sorted(
                {
                    str(m.get("id") or "")
                    for m in (data.get("data") or [])
                    if isinstance(m, dict) and m.get("id")
                }
            )
            return {"ok": True, "models": models}
        except (urllib.error.URLError, socket.timeout, Exception) as exc:
            return {"ok": False, "models": [], "error": str(exc)[:300]}

    def _build_openai_payload(
        self,
        messages: List[Dict[str, Any]],
        tools: Optional[List[Dict[str, Any]]] = None,
        max_tokens: Optional[int] = None,
        stream: bool = False,
    ) -> Tuple[str, Dict[str, str], Dict[str, Any]]:
        url = self.config.base_url.rstrip("/") + "/chat/completions"
        is_official_openai = "api.openai.com" in (self.config.base_url or "").lower()
        strip_keys = {"_gemini_parts", "gemini_call_id"}
        if is_official_openai:
            strip_keys.add("reasoning_content")
        sanitized_messages: List[Dict[str, Any]] = []
        for m in messages:
            cm: Dict[str, Any] = {k: v for k, v in m.items() if k not in strip_keys}
            if isinstance(cm.get("tool_calls"), list):
                clean_tcs = []
                for tc in cm["tool_calls"]:
                    if isinstance(tc, dict):
                        ctc = {
                            tk: tv
                            for tk, tv in tc.items()
                            if tk not in ("thought_signature", "gemini_call_id")
                        }
                        clean_tcs.append(ctc)
                    else:
                        clean_tcs.append(tc)
                cm["tool_calls"] = clean_tcs
            sanitized_messages.append(cm)
        body: Dict[str, Any] = {
            "model": self.config.model,
            "messages": sanitized_messages,
        }
        if stream:
            body["stream"] = True
        if not _is_reasoning_model(self.config.model):
            body["temperature"] = 0.4
        if max_tokens is not None:
            key = "max_completion_tokens" if _is_reasoning_model(self.config.model) else "max_tokens"
            body[key] = int(max_tokens)
        if tools:
            body["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": t["name"],
                        "description": t["description"],
                        "parameters": t["parameters"],
                    },
                }
                for t in tools
            ]
            body["tool_choice"] = "auto"

        headers = {"Content-Type": "application/json"}
        if self.config.api_key:
            headers["Authorization"] = f"Bearer {self.config.api_key}"
        return url, headers, body

    def _chat_openai_compatible(
        self,
        messages: List[Dict[str, Any]],
        tools: Optional[List[Dict[str, Any]]] = None,
        max_tokens: Optional[int] = None,
    ) -> LLMResponse:
        url, headers, body = self._build_openai_payload(messages, tools, max_tokens=max_tokens, stream=False)
        req = urllib.request.Request(
            url,
            data=json.dumps(body).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.config.timeout) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"LLM HTTP {exc.code}: {err_body[:400]}") from exc

        msg = (data.get("choices") or [{}])[0].get("message") or {}
        raw_content = str(msg.get("content") or "")
        thinking = str(msg.get("reasoning_content") or msg.get("reasoning") or "")
        inline_think, content = _split_think_tags(raw_content)
        if inline_think:
            thinking = f"{thinking}\n{inline_think}".strip() if thinking else inline_think
        calls: List[ToolCall] = []
        for tc in msg.get("tool_calls") or []:
            fn = tc.get("function") or {}
            raw_args = fn.get("arguments") or "{}"
            try:
                parsed = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
            except Exception:
                parsed = {}
            calls.append(
                ToolCall(
                    id=str(tc.get("id") or f"call_{len(calls)}"),
                    name=str(fn.get("name") or ""),
                    arguments=parsed,
                )
            )
        return LLMResponse(content=content, tool_calls=calls, raw_message=msg, thinking=thinking)

    def _chat_openai_compatible_stream(
        self,
        messages: List[Dict[str, Any]],
        tools: Optional[List[Dict[str, Any]]] = None,
        max_tokens: Optional[int] = None,
    ) -> Iterator[Dict[str, Any]]:
        url, headers, body = self._build_openai_payload(messages, tools, max_tokens=max_tokens, stream=True)
        headers["Accept"] = "text/event-stream"
        req = urllib.request.Request(
            url,
            data=json.dumps(body).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        thinking_chunks: List[str] = []
        content_chunks: List[str] = []
        tc_acc: Dict[int, Dict[str, Any]] = {}
        think_parser = _ThinkTagStreamParser()

        try:
            with urllib.request.urlopen(req, timeout=self.config.timeout) as resp:
                while True:
                    raw_line = resp.readline()
                    if not raw_line:
                        break
                    line = raw_line.decode("utf-8", errors="replace").strip()
                    if not line or line.startswith(":") or not line.startswith("data:"):
                        continue
                    data_str = line[5:].strip()
                    if data_str == "[DONE]":
                        break
                    try:
                        chunk = json.loads(data_str)
                    except json.JSONDecodeError:
                        continue
                    choices = chunk.get("choices") or []
                    if not choices:
                        continue
                    delta = choices[0].get("delta") or {}
                    if not isinstance(delta, dict):
                        continue

                    r_text = delta.get("reasoning_content") or delta.get("reasoning")
                    if r_text:
                        rs = str(r_text)
                        thinking_chunks.append(rs)
                        yield {"type": "thinking_delta", "text": rs}

                    c_text = delta.get("content")
                    if c_text:
                        for ev_type, piece in think_parser.feed(str(c_text)):
                            if not piece:
                                continue
                            if ev_type == "thinking_delta":
                                thinking_chunks.append(piece)
                            else:
                                content_chunks.append(piece)
                            yield {"type": ev_type, "text": piece}

                    for tc in delta.get("tool_calls") or []:
                        if not isinstance(tc, dict):
                            continue
                        idx = int(tc.get("index", 0))
                        entry = tc_acc.setdefault(
                            idx,
                            {"id": "", "type": "function", "function": {"name": "", "arguments": ""}},
                        )
                        if tc.get("id"):
                            entry["id"] = str(tc["id"])
                        fn = tc.get("function") or {}
                        if fn.get("name"):
                            entry["function"]["name"] += str(fn["name"])
                        if fn.get("arguments"):
                            entry["function"]["arguments"] += str(fn["arguments"])
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"LLM HTTP {exc.code}: {err_body[:400]}") from exc

        for ev_type, piece in think_parser.finalize():
            if not piece:
                continue
            if ev_type == "thinking_delta":
                thinking_chunks.append(piece)
            else:
                content_chunks.append(piece)
            yield {"type": ev_type, "text": piece}

        raw_tcs: List[Dict[str, Any]] = []
        calls: List[ToolCall] = []
        for idx in sorted(tc_acc.keys()):
            entry = tc_acc[idx]
            cid = entry["id"] or f"call_{len(calls)}"
            entry["id"] = cid
            raw_args = entry["function"]["arguments"] or "{}"
            try:
                parsed = json.loads(raw_args)
            except Exception:
                parsed = {}
            calls.append(ToolCall(id=cid, name=entry["function"]["name"], arguments=parsed))
            raw_tcs.append(entry)

        full_content = "".join(content_chunks)
        full_thinking = "".join(thinking_chunks)
        raw_msg: Dict[str, Any] = {"role": "assistant", "content": full_content}
        if full_thinking:
            raw_msg["reasoning_content"] = full_thinking
        if raw_tcs:
            raw_msg["tool_calls"] = raw_tcs
        yield {
            "type": "response",
            "response": LLMResponse(
                content=full_content,
                tool_calls=calls,
                raw_message=raw_msg,
                thinking=full_thinking,
            ),
        }

    def _build_gemini_request(
        self,
        messages: List[Dict[str, Any]],
        tools: Optional[List[Dict[str, Any]]] = None,
        max_tokens: Optional[int] = None,
        stream: bool = False,
        include_thoughts: Optional[bool] = None,
    ) -> Tuple[str, Dict[str, Any]]:
        base = self.config.base_url.rstrip("/")
        if not base.endswith("/v1beta") and not base.endswith("/v1"):
            base = base + "/v1beta"
        model_name = self.config.model.strip()
        if model_name.startswith("models/"):
            model_name = model_name[len("models/") :]
        if stream:
            url = f"{base}/models/{model_name}:streamGenerateContent?alt=sse&key={self.config.api_key}"
        else:
            url = f"{base}/models/{model_name}:generateContent?key={self.config.api_key}"
        system_texts: List[str] = []
        contents: List[Dict[str, Any]] = []
        for m in messages:
            role = m.get("role")
            if role == "system":
                system_texts.append(str(m.get("content") or ""))
            elif role == "user":
                user_text = str(m.get("content") or "")
                # Coalesce consecutive plain-text user turns (e.g. after an interrupted call)
                if (
                    contents
                    and contents[-1].get("role") == "user"
                    and all("text" in pt for pt in (contents[-1].get("parts") or []))
                ):
                    contents[-1]["parts"].append({"text": user_text})
                else:
                    contents.append({"role": "user", "parts": [{"text": user_text}]})
            elif role == "assistant":
                raw_gem_parts = m.get("_gemini_parts")
                if isinstance(raw_gem_parts, list) and raw_gem_parts:
                    contents.append({"role": "model", "parts": list(raw_gem_parts)})
                    continue
                parts: List[Dict[str, Any]] = []
                if m.get("content"):
                    parts.append({"text": str(m["content"])})
                for tc in m.get("tool_calls") or []:
                    fn = tc.get("function") or {}
                    try:
                        args = json.loads(fn.get("arguments") or "{}")
                    except Exception:
                        args = {}
                    fc_payload: Dict[str, Any] = {"name": fn.get("name", ""), "args": args}
                    if tc.get("gemini_call_id"):
                        fc_payload["id"] = str(tc["gemini_call_id"])
                    sig = str(tc.get("thought_signature") or "").strip() or "skip_thought_signature_validator"
                    parts.append({"functionCall": fc_payload, "thoughtSignature": sig})
                if parts:
                    contents.append({"role": "model", "parts": parts})
            elif role == "tool":
                fn_resp: Dict[str, Any] = {
                    "name": str(m.get("name") or "tool"),
                    "response": {"result": str(m.get("content") or "")},
                }
                if m.get("gemini_call_id"):
                    fn_resp["id"] = str(m["gemini_call_id"])
                fn_part = {"functionResponse": fn_resp}
                # Coalesce parallel tool results into ONE user turn as required by Gemini REST
                if (
                    contents
                    and contents[-1].get("role") == "user"
                    and contents[-1].get("parts")
                    and all("functionResponse" in pt for pt in contents[-1]["parts"])
                ):
                    contents[-1]["parts"].append(fn_part)
                else:
                    contents.append({"role": "user", "parts": [fn_part]})

        body: Dict[str, Any] = {"contents": contents}
        gen_cfg: Dict[str, Any] = {}
        if max_tokens is not None:
            gen_cfg["maxOutputTokens"] = int(max_tokens)
        use_thoughts = _gemini_supports_include_thoughts(model_name) if include_thoughts is None else include_thoughts
        if use_thoughts:
            gen_cfg["thinkingConfig"] = {"includeThoughts": True}
        if gen_cfg:
            body["generationConfig"] = gen_cfg
        if system_texts:
            body["systemInstruction"] = {"parts": [{"text": "\n\n".join(system_texts)}]}
        if tools:
            body["tools"] = [
                {
                    "functionDeclarations": [
                        {
                            "name": t["name"],
                            "description": t["description"],
                            "parameters": _sanitize_schema_for_gemini(t["parameters"]),
                        }
                        for t in tools
                    ]
                }
            ]
        return url, body

    def _chat_gemini(
        self,
        messages: List[Dict[str, Any]],
        tools: Optional[List[Dict[str, Any]]] = None,
        max_tokens: Optional[int] = None,
    ) -> LLMResponse:
        include_thoughts = _gemini_supports_include_thoughts(self.config.model)
        data: Dict[str, Any] = {}
        for attempt in range(2):
            url, body = self._build_gemini_request(
                messages,
                tools,
                max_tokens=max_tokens,
                stream=False,
                include_thoughts=include_thoughts if attempt == 0 else False,
            )
            req = urllib.request.Request(
                url,
                data=json.dumps(body).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=self.config.timeout) as resp:
                    data = json.loads(resp.read().decode("utf-8", errors="replace"))
                break
            except urllib.error.HTTPError as exc:
                err_body = exc.read().decode("utf-8", errors="replace")
                if attempt == 0 and include_thoughts and exc.code == 400 and "thinking" in err_body.lower():
                    include_thoughts = False
                    continue
                raise RuntimeError(f"Gemini HTTP {exc.code}: {err_body[:800]}") from exc

        parts = (
            ((data.get("candidates") or [{}])[0].get("content") or {}).get("parts") or []
        )
        raw_parts = list(parts)
        thinking_parts: List[str] = []
        texts: List[str] = []
        calls: List[ToolCall] = []
        raw_tcs: List[Dict[str, Any]] = []
        for p in parts:
            if not isinstance(p, dict):
                continue
            if "text" in p:
                if p.get("thought"):
                    thinking_parts.append(str(p["text"]))
                    continue
                texts.append(str(p["text"]))
            elif "functionCall" in p:
                fc = p["functionCall"]
                cid = str(fc.get("id") or f"gem_{len(calls)}")
                fc_id = str(fc.get("id") or "")
                sig = str(p.get("thoughtSignature") or p.get("thought_signature") or "")
                args = dict(fc.get("args") or {})
                calls.append(
                    ToolCall(
                        id=cid,
                        name=str(fc.get("name") or ""),
                        arguments=args,
                        thought_signature=sig,
                        provider_call_id=fc_id,
                    )
                )
                raw_tc: Dict[str, Any] = {
                    "id": cid,
                    "type": "function",
                    "function": {"name": fc.get("name", ""), "arguments": json.dumps(args)},
                    "thought_signature": sig,
                }
                if fc_id:
                    raw_tc["gemini_call_id"] = fc_id
                raw_tcs.append(raw_tc)
        joined_text = "\n".join(texts)
        joined_thinking = "\n".join(thinking_parts)
        raw_msg: Dict[str, Any] = {"role": "assistant", "content": joined_text}
        if raw_tcs:
            raw_msg["tool_calls"] = raw_tcs
        if raw_parts:
            raw_msg["_gemini_parts"] = raw_parts
        return LLMResponse(content=joined_text, tool_calls=calls, raw_message=raw_msg, thinking=joined_thinking)

    def _chat_gemini_stream(
        self,
        messages: List[Dict[str, Any]],
        tools: Optional[List[Dict[str, Any]]] = None,
        max_tokens: Optional[int] = None,
    ) -> Iterator[Dict[str, Any]]:
        include_thoughts = _gemini_supports_include_thoughts(self.config.model)
        raw_parts: List[Dict[str, Any]] = []
        thinking_parts: List[str] = []
        texts: List[str] = []
        calls: List[ToolCall] = []
        raw_tcs: List[Dict[str, Any]] = []

        for attempt in range(2):
            url, body = self._build_gemini_request(
                messages,
                tools,
                max_tokens=max_tokens,
                stream=True,
                include_thoughts=include_thoughts if attempt == 0 else False,
            )
            req = urllib.request.Request(
                url,
                data=json.dumps(body).encode("utf-8"),
                headers={"Content-Type": "application/json", "Accept": "text/event-stream"},
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=self.config.timeout) as resp:
                    while True:
                        raw_line = resp.readline()
                        if not raw_line:
                            break
                        line = raw_line.decode("utf-8", errors="replace").strip()
                        if not line or line.startswith(":") or not line.startswith("data:"):
                            continue
                        data_str = line[5:].strip()
                        if data_str == "[DONE]":
                            break
                        try:
                            chunk = json.loads(data_str)
                        except json.JSONDecodeError:
                            continue
                        parts = (
                            ((chunk.get("candidates") or [{}])[0].get("content") or {}).get("parts") or []
                        )
                        for p in parts:
                            if not isinstance(p, dict):
                                continue
                            keys = set(p.keys())
                            if "text" in p:
                                t_str = str(p["text"])
                                if p.get("thought"):
                                    if (
                                        keys == {"thought", "text"}
                                        and raw_parts
                                        and set(raw_parts[-1].keys()) == {"thought", "text"}
                                        and raw_parts[-1].get("thought")
                                    ):
                                        raw_parts[-1]["text"] += t_str
                                    else:
                                        raw_parts.append(dict(p))
                                    if t_str:
                                        thinking_parts.append(t_str)
                                        yield {"type": "thinking_delta", "text": t_str}
                                else:
                                    if (
                                        keys == {"text"}
                                        and raw_parts
                                        and set(raw_parts[-1].keys()) == {"text"}
                                    ):
                                        raw_parts[-1]["text"] += t_str
                                    else:
                                        raw_parts.append(dict(p))
                                    if t_str:
                                        texts.append(t_str)
                                        yield {"type": "content_delta", "text": t_str}
                            elif "functionCall" in p:
                                raw_parts.append(dict(p))
                                fc = p["functionCall"]
                                cid = str(fc.get("id") or f"gem_{len(calls)}")
                                fc_id = str(fc.get("id") or "")
                                sig = str(p.get("thoughtSignature") or p.get("thought_signature") or "")
                                args = dict(fc.get("args") or {})
                                calls.append(
                                    ToolCall(
                                        id=cid,
                                        name=str(fc.get("name") or ""),
                                        arguments=args,
                                        thought_signature=sig,
                                        provider_call_id=fc_id,
                                    )
                                )
                                raw_tc: Dict[str, Any] = {
                                    "id": cid,
                                    "type": "function",
                                    "function": {"name": fc.get("name", ""), "arguments": json.dumps(args)},
                                    "thought_signature": sig,
                                }
                                if fc_id:
                                    raw_tc["gemini_call_id"] = fc_id
                                raw_tcs.append(raw_tc)
                            else:
                                raw_parts.append(dict(p))
                break
            except urllib.error.HTTPError as exc:
                err_body = exc.read().decode("utf-8", errors="replace")
                if attempt == 0 and include_thoughts and exc.code == 400 and "thinking" in err_body.lower():
                    include_thoughts = False
                    continue
                raise RuntimeError(f"Gemini HTTP {exc.code}: {err_body[:800]}") from exc

        joined_text = "".join(texts)
        joined_thinking = "".join(thinking_parts)
        raw_msg: Dict[str, Any] = {"role": "assistant", "content": joined_text}
        if raw_tcs:
            raw_msg["tool_calls"] = raw_tcs
        if raw_parts:
            raw_msg["_gemini_parts"] = raw_parts
        yield {
            "type": "response",
            "response": LLMResponse(
                content=joined_text,
                tool_calls=calls,
                raw_message=raw_msg,
                thinking=joined_thinking,
            ),
        }
