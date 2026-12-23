"""LM Studio client (OpenAI-compatible) hardened for local models.

Local models (esp. Qwen3 with thinking mode) like to wrap JSON in code fences,
emit  blocks, or add stray prose. This module:
  * asks for json_object response format,
  * disables Qwen3 thinking via chat_template_kwargs (falls back if unsupported),
  * salvages JSON out of messy output,
  * does one repair retry through the model itself.
"""

from __future__ import annotations

import json
import re
from typing import Any

from .config import Config
from .util import log

_THINK_OPEN = re.compile(r"<think(?:ing)?[^>]*>", re.IGNORECASE)
_THINK_CLOSE = re.compile(r"</think(?:ing)?\s*>", re.IGNORECASE)
_FENCE = re.compile(r"```(?:json)?\s*|\s*```", re.IGNORECASE)


class LLMUnavailable(RuntimeError):
    pass


def _strip_thinking(text: str) -> str:
    # remove full think blocks and any dangling open/close tags
    text = re.sub(r"<think(?:ing)?[^>]*>.*?</think(?:ing)?\s*>", "", text, flags=re.IGNORECASE | re.DOTALL)
    text = _THINK_OPEN.sub("", text)
    text = _THINK_CLOSE.sub("", text)
    return text


def extract_json(text: str) -> Any:
    """Best-effort extraction of the first JSON object/array in model output."""
    text = _strip_thinking(text)
    text = _FENCE.sub("\n", text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    # scan for the first balanced {...} or [...] (string-aware)
    for opener, closer in (("{", "}"), ("[", "]")):
        start = text.find(opener)
        while start != -1:
            depth, in_str, esc = 0, False, False
            for i in range(start, len(text)):
                ch = text[i]
                if in_str:
                    if esc:
                        esc = False
                    elif ch == "\\":
                        esc = True
                    elif ch == '"':
                        in_str = False
                else:
                    if ch == '"':
                        in_str = True
                    elif ch == opener:
                        depth += 1
                    elif ch == closer:
                        depth -= 1
                        if depth == 0:
                            chunk = text[start:i + 1]
                            try:
                                return json.loads(chunk)
                            except json.JSONDecodeError:
                                break
            start = text.find(opener, start + 1)
    raise ValueError(f"Could not extract JSON from model output:\n{text[:600]}")


class LLM:
    def __init__(self, cfg: Config) -> None:
        from openai import OpenAI

        self.cfg = cfg
        self._client = OpenAI(base_url=cfg.base_url, api_key="lm-studio", timeout=cfg.llm_timeout)
        self._supports_thinking_kwarg = True

    def check(self) -> str:
        """Fail fast with a friendly message if LM Studio isn't serving."""
        try:
            models = self._client.models.list()
        except Exception as exc:
            raise LLMUnavailable(
                f"Cannot reach LM Studio at {self.cfg.base_url}. Open LM Studio, enable the "
                f"local server (Developer tab) and load model '{self.cfg.model}'. ({exc})"
            ) from exc
        ids = [m.id for m in models.data]
        if self.cfg.model not in ids:
            log.warning("model '%s' not in LM Studio's list %s — trying anyway", self.cfg.model, ids)
        return self.cfg.model

    def chat(self, system: str, user: str, temperature: float = 0.3, max_tokens: int = 4096) -> str:
        kwargs: dict[str, Any] = {
            "model": self.cfg.model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if self._supports_thinking_kwarg:
            # Qwen3's chat template reads enable_thinking; some builds read
            # thinking — send both, and the error path below drops them if the
            # template refuses unknown keys
            kwargs["extra_body"] = {"chat_template_kwargs":
                                    {"enable_thinking": False, "thinking": False}}
        try:
            resp = self._client.chat.completions.create(**kwargs)
        except Exception as exc:
            msg = str(exc).lower()
            if self._supports_thinking_kwarg and ("chat_template_kwargs" in msg or "thinking" in msg or "template" in msg):
                log.info("LM Studio rejected chat_template_kwargs — retrying without it")
                self._supports_thinking_kwarg = False
                kwargs.pop("extra_body")
                resp = self._client.chat.completions.create(**kwargs)
            else:
                raise LLMUnavailable(f"LLM request failed: {exc}") from exc
        msg = resp.choices[0].message
        content = msg.content or ""
        if not content.strip():
            # Some Qwen3/LM Studio setups dump everything into reasoning_content
            # when the token budget is tight; salvage from there if content is empty.
            extra = getattr(msg, "model_extra", None) or {}
            content = (getattr(msg, "reasoning_content", None)
                       or extra.get("reasoning")
                       or extra.get("reasoning_content")
                       or "")
        return content

    def chat_json(self, system: str, user: str, temperature: float = 0.2, max_tokens: int = 4096) -> Any:
        """Chat and return parsed JSON, with one model-powered repair retry."""
        try:
            raw = self.chat(system + "\nRespond with valid JSON only — no prose, no code fences.",
                            user, temperature=temperature, max_tokens=max_tokens)
            return extract_json(raw)
        except (ValueError, json.JSONDecodeError) as first_exc:
            log.warning("model returned bad JSON, attempting repair retry: %s", str(first_exc)[:200])
        try:
            broken = self.chat(system, user, temperature=temperature, max_tokens=max_tokens)
            return extract_json(broken)
        except Exception as exc:
            raise ValueError(f"LLM failed to produce valid JSON after repair retry: {exc}") from exc
