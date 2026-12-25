"""Provider-neutral LLM client using only Python stdlib (urllib.request).

Supported providers:
  - ``openai_compatible``: OpenAI, DeepSeek, Qwen/DashScope, OpenRouter, Moonshot,
    Ollama (``http://127.0.0.1:11434/v1``), LM Studio, or any Chat Completions
    endpoint supporting tool calls.
  - ``gemini``: Google Gemini ``generateContent`` REST API with function calling.

License note: This repository is ``MIT + NO CLAUDE``. Do not add Anthropic or
Claude SDK calls/defaults here.
"""

from __future__ import annotations

import json
import os
import stat
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

CONFIG_PATH = Path.home() / ".config" / "stellaris-council" / "llm_config.json"


@dataclass
class LLMConfig:
    provider: str = "openai_compatible"  # "openai_compatible" | "gemini"
    base_url: str = "https://api.deepseek.com/v1"
    api_key: str = ""
    model: str = "deepseek-chat"
    timeout: float = 60.0

    def is_configured(self) -> bool:
        if self.provider == "openai_compatible" and (
            "127.0.0.1" in self.base_url or "localhost" in self.base_url
        ):
            return bool(self.model)
        return bool(self.api_key and self.model)

    def public_dict(self) -> Dict[str, Any]:
        masked = ""
        if self.api_key:
            masked = (
                self.api_key[:4] + "…" + self.api_key[-3:]
                if len(self.api_key) > 10
                else "***"
            )
        return {
            "provider": self.provider,
            "base_url": self.base_url,
            "model": self.model,
            "api_key_set": bool(self.api_key),
            "api_key_masked": masked,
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

    if not cfg.api_key:
        if os.environ.get("DEEPSEEK_API_KEY"):
            cfg.provider = "openai_compatible"
            cfg.base_url = env_base or "https://api.deepseek.com/v1"
            cfg.api_key = os.environ["DEEPSEEK_API_KEY"]
            cfg.model = env_model or "deepseek-chat"
        elif os.environ.get("OPENAI_API_KEY"):
            cfg.provider = "openai_compatible"
            cfg.base_url = env_base or "https://api.openai.com/v1"
            cfg.api_key = os.environ["OPENAI_API_KEY"]
            cfg.model = env_model or "gpt-4o-mini"
        elif os.environ.get("GEMINI_API_KEY"):
            cfg.provider = "gemini"
            cfg.base_url = env_base or "https://generativelanguage.googleapis.com/v1beta"
            cfg.api_key = os.environ["GEMINI_API_KEY"]
            cfg.model = env_model or "gemini-2.5-flash"

    return cfg


def save_llm_config(cfg: LLMConfig) -> None:
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(
        json.dumps(
            {
                "provider": cfg.provider,
                "base_url": cfg.base_url,
                "api_key": cfg.api_key,
                "model": cfg.model,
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


@dataclass
class LLMResponse:
    content: str = ""
    tool_calls: List[ToolCall] = field(default_factory=list)
    raw_message: Dict[str, Any] = field(default_factory=dict)


class LLMClient:
    def __init__(self, config: Optional[LLMConfig] = None) -> None:
        self.config = config or load_llm_config()

    def chat(
        self,
        messages: List[Dict[str, Any]],
        tools: Optional[List[Dict[str, Any]]] = None,
    ) -> LLMResponse:
        if self.config.provider == "gemini":
            return self._chat_gemini(messages, tools)
        return self._chat_openai_compatible(messages, tools)

    def _chat_openai_compatible(
        self,
        messages: List[Dict[str, Any]],
        tools: Optional[List[Dict[str, Any]]] = None,
    ) -> LLMResponse:
        url = self.config.base_url.rstrip("/") + "/chat/completions"
        body: Dict[str, Any] = {
            "model": self.config.model,
            "messages": messages,
            "temperature": 0.4,
        }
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
        content = str(msg.get("content") or "")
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
        return LLMResponse(content=content, tool_calls=calls, raw_message=msg)

    def _chat_gemini(
        self,
        messages: List[Dict[str, Any]],
        tools: Optional[List[Dict[str, Any]]] = None,
    ) -> LLMResponse:
        base = self.config.base_url.rstrip("/")
        url = f"{base}/models/{self.config.model}:generateContent?key={self.config.api_key}"
        system_texts: List[str] = []
        contents: List[Dict[str, Any]] = []
        for m in messages:
            role = m.get("role")
            if role == "system":
                system_texts.append(str(m.get("content") or ""))
            elif role == "user":
                contents.append({"role": "user", "parts": [{"text": str(m.get("content") or "")}]})
            elif role == "assistant":
                parts: List[Dict[str, Any]] = []
                if m.get("content"):
                    parts.append({"text": str(m["content"])})
                for tc in m.get("tool_calls") or []:
                    fn = tc.get("function") or {}
                    try:
                        args = json.loads(fn.get("arguments") or "{}")
                    except Exception:
                        args = {}
                    parts.append({"functionCall": {"name": fn.get("name", ""), "args": args}})
                if parts:
                    contents.append({"role": "model", "parts": parts})
            elif role == "tool":
                contents.append(
                    {
                        "role": "user",
                        "parts": [
                            {
                                "functionResponse": {
                                    "name": str(m.get("name") or "tool"),
                                    "response": {"result": str(m.get("content") or "")},
                                }
                            }
                        ],
                    }
                )

        body: Dict[str, Any] = {"contents": contents}
        if system_texts:
            body["systemInstruction"] = {"parts": [{"text": "\n\n".join(system_texts)}]}
        if tools:
            body["tools"] = [
                {
                    "functionDeclarations": [
                        {
                            "name": t["name"],
                            "description": t["description"],
                            "parameters": t["parameters"],
                        }
                        for t in tools
                    ]
                }
            ]

        req = urllib.request.Request(
            url,
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.config.timeout) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"Gemini HTTP {exc.code}: {err_body[:400]}") from exc

        parts = (
            ((data.get("candidates") or [{}])[0].get("content") or {}).get("parts") or []
        )
        texts: List[str] = []
        calls: List[ToolCall] = []
        raw_tcs: List[Dict[str, Any]] = []
        for p in parts:
            if "text" in p:
                texts.append(str(p["text"]))
            elif "functionCall" in p:
                fc = p["functionCall"]
                cid = f"gem_{len(calls)}"
                args = dict(fc.get("args") or {})
                calls.append(ToolCall(id=cid, name=str(fc.get("name") or ""), arguments=args))
                raw_tcs.append(
                    {
                        "id": cid,
                        "type": "function",
                        "function": {"name": fc.get("name", ""), "arguments": json.dumps(args)},
                    }
                )
        raw_msg: Dict[str, Any] = {"role": "assistant", "content": "\n".join(texts)}
        if raw_tcs:
            raw_msg["tool_calls"] = raw_tcs
        return LLMResponse(content="\n".join(texts), tool_calls=calls, raw_message=raw_msg)
