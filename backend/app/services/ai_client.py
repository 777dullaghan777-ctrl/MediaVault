"""Shared AI provider configuration and JSON completion client.

Supports any OpenAI-compatible Chat Completions endpoint (OpenAI, OpenRouter,
DeepSeek, Groq, local Ollama / LM Studio, etc.).
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import time
from typing import Any, Literal

import httpx
from fastapi import HTTPException
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.config import REPO_DIR, settings
from app.database.models import AppSettingRecord
from app.importers.base import resolve_outbound_proxy
from app.schemas.settings import AiTestResponse

DEFAULT_AI_BASE_URL = "https://api.openai.com/v1"
DEFAULT_AI_MODEL = "gpt-4o-mini"

DEFAULT_FALLBACK_MODELS: list[str] = [
    "gpt-4o-mini",
    "gpt-4.1-mini",
    "gpt-4o",
]

PRESET_MODELS: list[str] = [
    "gpt-4o-mini",
    "gpt-4.1",
    "gpt-4.1-mini",
    "gpt-4o",
    "anthropic/claude-sonnet-4",
    "google/gemini-2.5-flash",
    "deepseek-chat",
    "llama-3.3-70b-versatile",
]

ENV_FILE_PATH = REPO_DIR / ".env"


@dataclass(frozen=True)
class AiResolvedConfig:
    api_key: str | None
    base_url: str
    model: str
    fallback_enabled: bool
    fallback_models: list[str]
    proxy_url: str | None


def upsert_env_var(env_var: str, value: str, env_path: Path | None = None) -> None:
    """Safely update or append ``env_var=value`` in ``.env`` without touching other keys."""
    target_path = env_path or ENV_FILE_PATH
    if target_path.is_file():
        lines = target_path.read_text(encoding="utf-8").splitlines()
    else:
        example_path = REPO_DIR / ".env.example"
        lines = (
            example_path.read_text(encoding="utf-8").splitlines()
            if example_path.is_file()
            else []
        )

    updated: list[str] = []
    replaced = False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith(f"{env_var}=") or stripped.startswith(f"# {env_var}="):
            updated.append(f"{env_var}={value}")
            replaced = True
        else:
            updated.append(line)

    if not replaced:
        updated.append(f"{env_var}={value}")

    target_path.parent.mkdir(parents=True, exist_ok=True)
    target_path.write_text("\n".join(updated) + "\n", encoding="utf-8")


def mask_api_key(api_key: str | None) -> str | None:
    if not api_key:
        return None
    cleaned = api_key.strip()
    if not cleaned:
        return None
    if len(cleaned) <= 8:
        return "••••" + cleaned[-2:] if len(cleaned) > 2 else "••••"
    return f"{cleaned[:4]}…{cleaned[-4:]}"


def _read_db_ai_settings(db: Session | None) -> dict[str, Any]:
    if db is None:
        return {}
    try:
        rec = db.get(AppSettingRecord, "ai")
    except SQLAlchemyError:
        return {}
    if rec is None or not rec.value_json:
        return {}
    try:
        parsed = json.loads(rec.value_json)
        return parsed if isinstance(parsed, dict) else {}
    except json.JSONDecodeError:
        return {}


def resolve_ai_config(db: Session | None = None) -> AiResolvedConfig:
    """Resolve effective AI configuration from DB ``app_settings``, env, and settings."""
    db_ai = _read_db_ai_settings(db)

    api_key = (
        os.environ.get("MEDIAVAULT_AI_API_KEY")
        or settings.ai_api_key
        or os.environ.get("OPENAI_API_KEY")
    )
    if api_key is not None:
        api_key = api_key.strip() or None

    db_base_url = str(db_ai.get("base_url") or "").strip().rstrip("/") or None
    base_url = (
        db_base_url
        or os.environ.get("MEDIAVAULT_AI_BASE_URL")
        or settings.ai_base_url
        or os.environ.get("OPENAI_BASE_URL")
        or DEFAULT_AI_BASE_URL
    ).strip().rstrip("/")

    db_model = str(db_ai.get("model") or "").strip() or None
    model = (
        db_model
        or os.environ.get("MEDIAVAULT_AI_MODEL")
        or settings.ai_model
        or DEFAULT_AI_MODEL
    ).strip()

    raw_fallback_enabled = db_ai.get("fallback_enabled")
    fallback_enabled = True if raw_fallback_enabled is None else bool(raw_fallback_enabled)

    raw_fallbacks = db_ai.get("fallback_models")
    if isinstance(raw_fallbacks, list):
        fallback_models = [str(m).strip() for m in raw_fallbacks if str(m).strip()]
    else:
        fallback_models = list(DEFAULT_FALLBACK_MODELS)

    resolved_proxy = resolve_outbound_proxy()
    return AiResolvedConfig(
        api_key=api_key,
        base_url=base_url,
        model=model,
        fallback_enabled=fallback_enabled,
        fallback_models=fallback_models,
        proxy_url=resolved_proxy,
    )


def extract_json_payload(raw_text: str, *, expect: Literal["array", "object"]) -> Any:
    """Parse a JSON array or object from raw LLM output (stripping markdown fences)."""
    text = raw_text.strip()
    if expect == "array":
        fence_match = re.search(r"```(?:json)?\s*(\[[\s\S]*?\])\s*```", text, re.IGNORECASE)
        if fence_match:
            text = fence_match.group(1)
        else:
            fence_obj = re.search(r"```(?:json)?\s*(\{[\s\S]*?\})\s*```", text, re.IGNORECASE)
            if fence_obj:
                text = fence_obj.group(1)
            else:
                start = text.find("[")
                end = text.rfind("]")
                if start != -1 and end != -1 and end > start:
                    text = text[start : end + 1]
                else:
                    obj_start = text.find("{")
                    obj_end = text.rfind("}")
                    if obj_start != -1 and obj_end != -1 and obj_end > obj_start:
                        text = text[obj_start : obj_end + 1]
        parsed = json.loads(text)
        if isinstance(parsed, dict) and "items" in parsed and isinstance(parsed["items"], list):
            return [x for x in parsed["items"] if isinstance(x, dict)]
        if not isinstance(parsed, list):
            raise ValueError("LLM response is not a JSON array")
        return [x for x in parsed if isinstance(x, dict)]

    fence_match = re.search(r"```(?:json)?\s*(\{[\s\S]*?\})\s*```", text, re.IGNORECASE)
    if fence_match:
        text = fence_match.group(1)
    else:
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end != -1 and end > start:
            text = text[start : end + 1]
    parsed = json.loads(text)
    if not isinstance(parsed, dict):
        raise ValueError("LLM response is not a JSON object")
    return parsed


def _parse_chat_response(resp: httpx.Response) -> str:
    content_type = (resp.headers.get("content-type") or "").lower()
    if "application/json" in content_type:
        raw_bytes = resp.read()
        data = json.loads(raw_bytes.decode("utf-8", errors="replace"))
        choices = data.get("choices") or []
        if choices and isinstance(choices[0], dict):
            msg = choices[0].get("message") or {}
            content = msg.get("content")
            if isinstance(content, str):
                return content
        return ""

    content_parts: list[str] = []
    for line in resp.iter_lines():
        if not line:
            continue
        if not line.startswith("data: "):
            # Handle plain JSON body returned without SSE prefix
            if line.lstrip().startswith("{") and not content_parts:
                try:
                    data = json.loads(line)
                    msg_content = ((data.get("choices") or [{}])[0].get("message") or {}).get(
                        "content"
                    )
                    if isinstance(msg_content, str):
                        return msg_content
                except Exception:
                    pass
            continue
        if line == "data: [DONE]":
            continue
        try:
            chunk = json.loads(line[6:])
            delta = ((chunk.get("choices") or [{}])[0].get("delta") or {}).get("content")
            if delta:
                content_parts.append(delta)
        except Exception:
            continue
    return "".join(content_parts)


def call_ai_json(
    prompt: str,
    *,
    system_prompt: str,
    db: Session | None = None,
    temperature: float = 0.7,
    expect: Literal["array", "object"] = "array",
    read_timeout: float = 45.0,
) -> tuple[str, Any]:
    """Call the configured OpenAI-compatible chat completion API and parse JSON payload."""
    cfg = resolve_ai_config(db)
    if not cfg.api_key:
        raise HTTPException(
            status_code=503,
            detail=(
                "Не задан API-ключ нейросети. Укажите его в «Настройки → Нейросеть» "
                "или в MEDIAVAULT_AI_API_KEY в .env."
            ),
        )

    url = f"{cfg.base_url}/chat/completions"
    headers = {
        "Authorization": f"Bearer {cfg.api_key}",
        "Content-Type": "application/json",
    }

    candidate_models: list[str] = [cfg.model]
    if cfg.fallback_enabled:
        for m in [*cfg.fallback_models, *DEFAULT_FALLBACK_MODELS]:
            if m and m not in candidate_models:
                candidate_models.append(m)

    last_exc: Exception | None = None
    last_detail: str | None = None
    proxy_candidates: list[str | None] = [cfg.proxy_url, None] if cfg.proxy_url else [None]

    for proxy in proxy_candidates:
        for candidate_model in candidate_models:
            body: dict[str, Any] = {
                "model": candidate_model,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": prompt},
                ],
                "temperature": temperature,
                "stream": True,
            }
            if "grok-4.6" in candidate_model.lower():
                body["reasoning_effort"] = "low"

            try:
                timeout = httpx.Timeout(connect=12.0, read=read_timeout, write=12.0, pool=12.0)
                with httpx.Client(timeout=timeout, proxy=proxy, trust_env=False) as client:
                    with client.stream("POST", url, headers=headers, json=body) as resp:
                        if resp.status_code in (429, 502, 503, 504):
                            err_body = resp.read().decode("utf-8", errors="replace")
                            last_detail = f"{candidate_model} ({resp.status_code}): {err_body[:200]}"
                            continue
                        if resp.status_code >= 400:
                            err_body = resp.read().decode("utf-8", errors="replace")
                            raise HTTPException(
                                status_code=502,
                                detail=f"Ошибка AI API ({resp.status_code}): {err_body[:300]}",
                            )
                        content = _parse_chat_response(resp)
                return candidate_model, extract_json_payload(content, expect=expect)
            except HTTPException:
                raise
            except Exception as exc:
                last_exc = exc
                continue

    raise HTTPException(
        status_code=502,
        detail=(
            f"Не удалось получить ответ от AI-провайдера ({cfg.base_url}) "
            f"через прокси {cfg.proxy_url}: {last_detail or last_exc}"
        ),
    )


def list_provider_models(
    db: Session | None = None,
) -> tuple[list[str], Literal["live", "preset"], str | None]:
    """Fetch available model IDs from provider ``GET /models``, with fallback to presets."""
    cfg = resolve_ai_config(db)

    def _merge_with_presets(live_ids: list[str]) -> list[str]:
        merged: list[str] = []
        for item in [cfg.model, *live_ids, *PRESET_MODELS]:
            cleaned = str(item).strip()
            if cleaned and cleaned not in merged:
                merged.append(cleaned)
        return merged

    if not cfg.api_key:
        return (
            _merge_with_presets([]),
            "preset",
            "API-ключ не задан — показан список рекомендуемых моделей.",
        )

    url = f"{cfg.base_url}/models"
    headers = {"Authorization": f"Bearer {cfg.api_key}"}
    proxy_candidates: list[str | None] = [cfg.proxy_url, None] if cfg.proxy_url else [None]
    last_error: str | None = None

    for proxy in proxy_candidates:
        try:
            with httpx.Client(
                timeout=httpx.Timeout(8.0),
                proxy=proxy,
                trust_env=False,
            ) as client:
                resp = client.get(url, headers=headers)
            if resp.status_code >= 400:
                last_error = f"HTTP {resp.status_code}"
                continue
            payload = resp.json()
            raw_list = payload.get("data") if isinstance(payload, dict) else None
            if isinstance(raw_list, list):
                ids = [
                    str(entry.get("id")).strip()
                    for entry in raw_list
                    if isinstance(entry, dict) and entry.get("id")
                ]
                if ids:
                    return _merge_with_presets(ids), "live", f"Загружено моделей с сервера: {len(ids)}"
        except Exception as exc:
            last_error = str(exc)
            continue

    return (
        _merge_with_presets([]),
        "preset",
        f"Не удалось получить список моделей с {cfg.base_url} ({last_error or 'ошибка сети'}) — показаны базовые пресеты.",
    )


def test_ai_connection(db: Session | None = None) -> AiTestResponse:
    """Verify connectivity and responsiveness of the configured primary model (no fallback)."""
    cfg = resolve_ai_config(db)
    if not cfg.api_key:
        return AiTestResponse(
            ok=False,
            model=cfg.model,
            latency_ms=0,
            detail="Не задан API-ключ нейросети.",
        )

    url = f"{cfg.base_url}/chat/completions"
    headers = {
        "Authorization": f"Bearer {cfg.api_key}",
        "Content-Type": "application/json",
    }
    body: dict[str, Any] = {
        "model": cfg.model,
        "messages": [{"role": "user", "content": "Reply with OK"}],
        "max_tokens": 16,
        "temperature": 0.0,
        "stream": False,
    }
    if "grok-4.6" in cfg.model.lower():
        body["reasoning_effort"] = "low"

    proxy_candidates: list[str | None] = [cfg.proxy_url, None] if cfg.proxy_url else [None]
    last_detail: str = "Нет соединения"
    started = time.perf_counter()

    for proxy in proxy_candidates:
        try:
            with httpx.Client(
                timeout=httpx.Timeout(connect=10.0, read=25.0, write=10.0, pool=10.0),
                proxy=proxy,
                trust_env=False,
            ) as client:
                resp = client.post(url, headers=headers, json=body)
            latency_ms = int((time.perf_counter() - started) * 1000)
            if resp.status_code >= 400:
                last_detail = f"HTTP {resp.status_code}: {resp.text[:220]}"
                continue
            data = resp.json()
            reply = (
                ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
            ).strip()
            return AiTestResponse(
                ok=True,
                model=cfg.model,
                latency_ms=latency_ms,
                detail=f"Модель {cfg.model} отвечает ({latency_ms} мс): «{reply[:60] or 'OK'}»",
            )
        except Exception as exc:
            last_detail = str(exc)
            continue

    latency_ms = int((time.perf_counter() - started) * 1000)
    return AiTestResponse(
        ok=False,
        model=cfg.model,
        latency_ms=latency_ms,
        detail=f"Ошибка проверки модели {cfg.model}: {last_detail}",
    )
