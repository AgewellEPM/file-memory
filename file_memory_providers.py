#!/usr/bin/env python3
from __future__ import annotations

"""Universal, model-agnostic AI provider layer.

Every provider answers the same two calls — complete_text (metadata
inference, vision preferred) and chat_complete (conversation) — so users
plug in whatever they already pay for, from any country:

  local      Ollama on this machine (privacy default; nothing leaves)
  claude     Claude Code subscription via the `claude` CLI (keyless)
  openai     ChatGPT/Codex subscription via the `codex` CLI (keyless),
             or OPENAI_API_KEY
  gemini     GEMINI_API_KEY / GOOGLE_API_KEY
  grok       XAI_API_KEY (x.ai)
  deepseek   DEEPSEEK_API_KEY (api.deepseek.com)
  qwen       DASHSCOPE_API_KEY (Alibaba DashScope, qwen-vl)
  kimi       MOONSHOT_API_KEY (Moonshot/Kimi vision)
  glm        ZHIPUAI_API_KEY (Zhipu GLM-4V)
  anthropic  ANTHROPIC_API_KEY (direct API)
  custom     ANY OpenAI-compatible endpoint via FILE_MEMORY_CUSTOM_URL
             (+ _KEY, _MODEL) — OpenRouter, llama.cpp server, anything.

OpenAI-compatible providers are pure DATA (OPENAI_COMPAT below) — adding
the next lab is four lines, not a code branch. Selection: explicit
--ai-provider > saved config (`models use X`) > auto chain (local first).
Providers that can't see images are skipped when an image is present.
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Optional

from file_memory_config import load_config, save_config_value

# OpenAI-compatible API providers: adding one = adding a dict entry.
OPENAI_COMPAT: dict[str, dict] = {
    "openai": {
        "url": "https://api.openai.com/v1",
        "key_env": "OPENAI_API_KEY",
        "model_env": "FILE_MEMORY_OPENAI_MODEL",
        "model": "gpt-4o",
        "vision": True,
        "note": "your OpenAI API key (or keyless via codex CLI)",
    },
    "grok": {
        "url": "https://api.x.ai/v1",
        "key_env": "XAI_API_KEY",
        "model_env": "FILE_MEMORY_GROK_MODEL",
        "model": "grok-4",
        "vision": True,
        "note": "your xAI key (console.x.ai)",
    },
    "deepseek": {
        "url": "https://api.deepseek.com/v1",
        "key_env": "DEEPSEEK_API_KEY",
        "model_env": "FILE_MEMORY_DEEPSEEK_MODEL",
        "model": "deepseek-chat",
        "vision": False,  # text-only API: used for chat/journal, skipped for images
        "note": "your DeepSeek key (text; images fall through to another provider)",
    },
    "qwen": {
        "url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "key_env": "DASHSCOPE_API_KEY",
        "model_env": "FILE_MEMORY_QWEN_MODEL",
        "model": "qwen-vl-max",
        "vision": True,
        "note": "your Alibaba DashScope key",
    },
    "kimi": {
        "url": "https://api.moonshot.cn/v1",
        "key_env": "MOONSHOT_API_KEY",
        "model_env": "FILE_MEMORY_KIMI_MODEL",
        "model": "moonshot-v1-8k-vision-preview",
        "vision": True,
        "note": "your Moonshot/Kimi key",
    },
    "glm": {
        "url": "https://open.bigmodel.cn/api/paas/v4",
        "key_env": "ZHIPUAI_API_KEY",
        "model_env": "FILE_MEMORY_GLM_MODEL",
        "model": "glm-4v-plus",
        "vision": True,
        "note": "your Zhipu key",
    },
    "custom": {
        "url_env": "FILE_MEMORY_CUSTOM_URL",
        "key_env": "FILE_MEMORY_CUSTOM_KEY",
        "model_env": "FILE_MEMORY_CUSTOM_MODEL",
        "model": "default",
        "vision": True,  # assume capable; endpoint owner knows their model
        "note": "any OpenAI-compatible endpoint (OpenRouter, llama.cpp, vLLM, …)",
    },
}

PROVIDER_ORDER = [
    "local", "claude", "openai", "gemini", "grok",
    "deepseek", "qwen", "kimi", "glm", "anthropic", "custom",
]

ANTHROPIC_DEFAULT_MODEL = os.environ.get("FILE_MEMORY_ANTHROPIC_MODEL", "claude-sonnet-4-6")


# ---------------------------------------------------------------------------
# Availability

def _has_cli(name: str) -> bool:
    if os.environ.get("LIST_APP_STORE") == "1":
        return False
    return shutil.which(name) is not None


def _compat_url(name: str) -> Optional[str]:
    spec = OPENAI_COMPAT[name]
    return os.environ.get(spec["url_env"]) if "url_env" in spec else spec["url"]


def _compat_ready(name: str) -> bool:
    spec = OPENAI_COMPAT[name]
    if "url_env" in spec and not os.environ.get(spec["url_env"]):
        return False
    if name == "openai" and _has_cli("codex"):
        return True
    return bool(os.environ.get(spec["key_env"]))


def _compat_model(name: str, override: Optional[str]) -> str:
    spec = OPENAI_COMPAT[name]
    return override or os.environ.get(spec.get("model_env", ""), "") or spec["model"]


def provider_status() -> list[dict]:
    from file_memory_ai import _ollama_list_models

    local_models = _ollama_list_models()
    rows = [
        {
            "name": "local",
            "ready": bool(local_models),
            "vision": True,
            "detail": (f"Ollama running ({len(local_models)} models)" if local_models
                       else "install/start Ollama + `ollama pull qwen3-vl`"),
            "note": "on-device — content never leaves this Mac",
        },
        {
            "name": "claude",
            "ready": _has_cli("claude"),
            "vision": True,
            "detail": ("claude CLI found (your Claude subscription)" if _has_cli("claude")
                       else "install Claude Code (claude.com/claude-code)"),
            "note": "keyless via your Claude subscription",
        },
    ]
    if os.environ.get("LIST_APP_STORE") == "1":
        # The Store edition is local-only. It neither discovers subscription
        # CLIs nor inherits cloud API keys from a developer shell.
        return rows[:1]
    for name, spec in OPENAI_COMPAT.items():
        ready = _compat_ready(name)
        if name == "openai":
            detail = ("codex CLI found (your ChatGPT subscription)" if _has_cli("codex")
                      else "OPENAI_API_KEY set" if ready
                      else "install Codex CLI or set OPENAI_API_KEY")
        elif "url_env" in spec:
            detail = (f"endpoint set: {_compat_url(name)}" if ready
                      else f"set {spec['url_env']} (+ {spec['key_env']})")
        else:
            detail = f"{spec['key_env']} set" if ready else f"set {spec['key_env']}"
        rows.append({"name": name, "ready": ready, "vision": spec["vision"],
                     "detail": detail, "note": spec["note"]})
    rows.insert(3, {
        "name": "gemini",
        "ready": bool(os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")),
        "vision": True,
        "detail": ("key set" if (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY"))
                   else "set GEMINI_API_KEY"),
        "note": "your Google key",
    })
    rows.append({
        "name": "anthropic",
        "ready": bool(os.environ.get("ANTHROPIC_API_KEY")),
        "vision": True,
        "detail": ("key set" if os.environ.get("ANTHROPIC_API_KEY")
                   else "set ANTHROPIC_API_KEY"),
        "note": "your Anthropic API key",
    })
    order = {name: idx for idx, name in enumerate(PROVIDER_ORDER)}
    rows.sort(key=lambda r: order.get(r["name"], 99))
    return rows


_ready_cache: tuple = (0.0, set())
_warned_skipped_default = False


def _ready_names() -> set[str]:
    """Ready-provider set, cached for 60s: resolve_chain runs per captured
    file, and each uncached probe costs PATH scans plus an Ollama HTTP
    round-trip (organize over 1k files must not pay that 1k times)."""
    global _ready_cache
    import time

    now = time.time()
    if now - _ready_cache[0] < 60.0:
        return _ready_cache[1]
    names = {p["name"] for p in provider_status() if p["ready"]}
    _ready_cache = (now, names)
    return names


def resolve_chain(explicit: Optional[str] = None, *, needs_vision: bool = False) -> list[str]:
    """Ordered providers to try. An explicit choice is honored alone (fail
    loudly rather than silently switching models on the user); otherwise
    the saved default leads and remaining ready providers back it up,
    local first among fallbacks (privacy default). Vision-incapable
    providers are dropped when an image is in play."""
    global _warned_skipped_default
    if os.environ.get("LIST_APP_STORE") == "1":
        if explicit not in (None, "auto", "local"):
            return []
        return ["local"] if "local" in _ready_names() else []
    if explicit and explicit != "auto":
        return [explicit]
    ready = _ready_names()
    chain = [p for p in PROVIDER_ORDER if p in ready]
    if needs_vision:
        no_vision = {name for name, spec in OPENAI_COMPAT.items() if not spec["vision"]}
        chain = [p for p in chain if p not in no_vision]
    configured = load_config().get("ai_provider")
    if configured and configured in chain:
        chain.remove(configured)
        chain.insert(0, configured)
    elif configured and not _warned_skipped_default:
        # The user's chosen provider is unavailable — degrading silently
        # would let them believe their model is doing the work.
        _warned_skipped_default = True
        print(
            f"[file_memory] configured provider '{configured}' is unavailable "
            f"(run: models); falling back to: {', '.join(chain) or 'filename heuristics'}",
            file=sys.stderr,
        )
    return chain


# ---------------------------------------------------------------------------
# OpenAI-compatible HTTP

def _openai_compat_call(
    url: str, key: Optional[str], model: str, messages: list[dict], timeout: float = 180.0
) -> Optional[str]:
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    req = urllib.request.Request(
        url.rstrip("/") + "/chat/completions",
        data=json.dumps({"model": model, "messages": messages}).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            data = json.loads(response.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as exc:
        print(f"[file_memory] provider HTTP {exc.code}: {exc.reason}", file=sys.stderr)
        return None
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
        print(f"[file_memory] provider unreachable: {exc}", file=sys.stderr)
        return None
    try:
        content = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        return None
    return content.strip() if isinstance(content, str) and content.strip() else None


def _openai_messages_with_image(prompt: str, image_b64: Optional[str], mime: str) -> list[dict]:
    if not image_b64:
        return [{"role": "user", "content": prompt}]
    return [{
        "role": "user",
        "content": [
            {"type": "text", "text": prompt},
            {"type": "image_url",
             "image_url": {"url": f"data:{mime};base64,{image_b64}"}},
        ],
    }]


def _compat_complete(
    name: str, prompt: str, image_b64: Optional[str], mime: str, model: Optional[str]
) -> Optional[str]:
    url = _compat_url(name)
    if not url:
        return None
    spec = OPENAI_COMPAT[name]
    if image_b64 and not spec["vision"]:
        return None
    return _openai_compat_call(
        url, os.environ.get(spec["key_env"]), _compat_model(name, model),
        _openai_messages_with_image(prompt, image_b64, mime),
    )


def _compat_chat(name: str, messages: list[dict], model: Optional[str]) -> Optional[str]:
    url = _compat_url(name)
    if not url:
        return None
    spec = OPENAI_COMPAT[name]
    return _openai_compat_call(
        url, os.environ.get(spec["key_env"]), _compat_model(name, model), messages
    )


# ---------------------------------------------------------------------------
# Subscription CLIs

def _claude_cli(prompt: str, image_path: Optional[str], model: Optional[str]) -> Optional[str]:
    # Prompt goes through stdin: --allowedTools is variadic and would
    # swallow a trailing positional prompt argument.
    cmd = ["claude", "-p", "--output-format", "text"]
    if model:
        cmd += ["--model", model]
    full_prompt = prompt
    if image_path:
        cmd += ["--allowedTools", "Read", "--add-dir", str(Path(image_path).parent)]
        full_prompt = (
            f"First use the Read tool to view the image file at {image_path}. "
            f"Then: {prompt}"
        )
    try:
        proc = subprocess.run(
            cmd, input=full_prompt,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=240,
        )
    except (subprocess.TimeoutExpired, FileNotFoundError) as exc:
        print(f"[file_memory] claude CLI failed: {exc}", file=sys.stderr)
        return None
    if proc.returncode != 0:
        print(f"[file_memory] claude CLI error: {proc.stderr.strip()[:200]}", file=sys.stderr)
        return None
    return proc.stdout.strip() or None


def _codex_cli(prompt: str, image_path: Optional[str], model: Optional[str]) -> Optional[str]:
    cmd = ["codex", "exec", "--skip-git-repo-check", "-s", "read-only"]
    if model:
        cmd += ["-m", model]
    if image_path:
        cmd += ["-i", image_path]
    cmd.append(prompt)
    try:
        proc = subprocess.run(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=240
        )
    except (subprocess.TimeoutExpired, FileNotFoundError) as exc:
        print(f"[file_memory] codex CLI failed: {exc}", file=sys.stderr)
        return None
    if proc.returncode != 0:
        print(f"[file_memory] codex CLI error: {proc.stderr.strip()[:200]}", file=sys.stderr)
        return None
    return proc.stdout.strip() or None


# ---------------------------------------------------------------------------
# Anthropic API (native format, not OpenAI-compatible)

def _anthropic_api(
    prompt: str, image_b64: Optional[str], mime: str, model: Optional[str]
) -> Optional[str]:
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        return None
    content: list = []
    if image_b64:
        content.append({
            "type": "image",
            "source": {"type": "base64", "media_type": mime, "data": image_b64},
        })
    content.append({"type": "text", "text": prompt})
    req = urllib.request.Request(
        "https://api.anthropic.com/v1/messages",
        data=json.dumps({
            "model": model or ANTHROPIC_DEFAULT_MODEL,
            "max_tokens": 4096,
            "messages": [{"role": "user", "content": content}],
        }).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "x-api-key": key,
            "anthropic-version": "2023-06-01",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=180) as response:
            data = json.loads(response.read().decode("utf-8", errors="replace"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
        print(f"[file_memory] anthropic API failed: {exc}", file=sys.stderr)
        return None
    blocks = data.get("content", [])
    text = "".join(b.get("text", "") for b in blocks if isinstance(b, dict))
    return text.strip() or None


# ---------------------------------------------------------------------------
# Unified entry points

def _model_for(
    name: str, chain_index: int, explicit_provider: Optional[str], explicit_model: Optional[str]
) -> Optional[str]:
    """Bind a model name to the ONE provider it belongs to.

    An explicit model applies to an explicitly chosen provider, or to the
    head of the auto chain — never to fallbacks (an Ollama model name fed
    to the claude CLI would poison every provider down the line). The
    saved `models use <provider> <model>` choice applies whenever its own
    provider is the one being tried."""
    if explicit_model:
        if explicit_provider and explicit_provider != "auto":
            return explicit_model
        if chain_index == 0:
            return explicit_model
        return None
    config = load_config()
    if name == config.get("ai_provider"):
        return config.get("ai_model") or None
    return None


def complete_text(
    prompt: str,
    *,
    image_b64: Optional[str] = None,
    image_path: Optional[str] = None,
    image_mime: str = "image/png",
    provider: Optional[str] = None,
    model: Optional[str] = None,
) -> tuple[Optional[str], Optional[str]]:
    """One completion (vision-aware) through the resolved provider chain.
    Returns (text, provider_used)."""
    from file_memory_ai import (
        _call_gemini,
        _call_ollama_generate,
        _ollama_list_models,
        _pick_local_metadata_model,
    )

    for index, name in enumerate(resolve_chain(provider, needs_vision=image_b64 is not None)):
        bound_model = _model_for(name, index, provider, model)
        text: Optional[str] = None
        if name == "local":
            local_model = bound_model or _pick_local_metadata_model(
                _ollama_list_models(), needs_vision=image_b64 is not None
            )
            if local_model:
                text = _call_ollama_generate(
                    local_model, prompt, [image_b64] if image_b64 else []
                )
        elif name == "claude":
            text = _claude_cli(prompt, image_path, bound_model)
        elif name == "openai":
            if _has_cli("codex"):
                text = _codex_cli(prompt, image_path, bound_model)
            if text is None and os.environ.get("OPENAI_API_KEY"):
                text = _compat_complete(name, prompt, image_b64, image_mime, bound_model)
        elif name in OPENAI_COMPAT:
            text = _compat_complete(name, prompt, image_b64, image_mime, bound_model)
        elif name == "gemini":
            parts: list[dict] = [{"text": prompt}]
            if image_b64:
                parts.append({"inlineData": {"mimeType": image_mime, "data": image_b64}})
            text = _call_gemini(parts, model=bound_model)
        elif name == "anthropic":
            text = _anthropic_api(prompt, image_b64, image_mime, bound_model)
        if text:
            return text, name
    return None, None


def chat_complete(
    messages: list[dict],
    *,
    provider: Optional[str] = None,
    model: Optional[str] = None,
) -> tuple[Optional[str], Optional[str]]:
    """One chat turn through the resolved chain. Returns (reply, provider)."""
    from file_memory_ai import _call_gemini, _ollama_chat

    def flatten(msgs: list[dict]) -> str:
        return "\n\n".join(
            f"[{m.get('role', 'user')}]\n{m.get('content', '')}" for m in msgs
        )

    for index, name in enumerate(resolve_chain(provider)):
        bound_model = _model_for(name, index, provider, model)
        reply: Optional[str] = None
        if name == "local":
            reply = _ollama_chat(messages, model=bound_model)
        elif name == "claude":
            reply = _claude_cli(flatten(messages), None, bound_model)
        elif name == "openai":
            if _has_cli("codex"):
                reply = _codex_cli(flatten(messages), None, bound_model)
            if reply is None and os.environ.get("OPENAI_API_KEY"):
                reply = _compat_chat(name, messages, bound_model)
        elif name in OPENAI_COMPAT:
            reply = _compat_chat(name, messages, bound_model)
        elif name == "gemini":
            reply = _call_gemini([{"text": flatten(messages)}], model=bound_model)
        elif name == "anthropic":
            reply = _anthropic_api(flatten(messages), None, "image/png", bound_model)
        if reply:
            return reply, name
    return None, None


# ---------------------------------------------------------------------------
# `models` command — see what's detected, pick your default, test it

def cmd_models(args: argparse.Namespace) -> None:
    action = getattr(args, "action", None) or "status"

    if action == "use":
        name = getattr(args, "provider", None)
        if not name or name not in PROVIDER_ORDER:
            raise ValueError(f"Pick a provider: {', '.join(PROVIDER_ORDER)}")
        save_config_value("ai_provider", name)
        if getattr(args, "model", None):
            save_config_value("ai_model", args.model)
        print(f"Default AI provider set: {name}"
              + (f" (model {args.model})" if getattr(args, "model", None) else ""))
        print("Everything — capture, journal, chat, menu bar — now uses it.")
        return

    if action == "test":
        name = getattr(args, "provider", None) or load_config().get("ai_provider") or "auto"
        print(f"Testing provider '{name}'…")
        reply, used = chat_complete(
            [{"role": "user", "content": "Reply with exactly: file_memory provider OK"}],
            provider=None if name == "auto" else name,
        )
        if reply:
            print(f"✓ {used}: {reply[:80]}")
        else:
            raise ValueError(f"provider '{name}' did not answer — see stderr above")
        return

    # status
    config = load_config()
    if getattr(args, "json", False):
        print(json.dumps({
            "default": config.get("ai_provider"),
            "default_model": config.get("ai_model"),
            "providers": provider_status(),
        }, ensure_ascii=False))
        return
    default = config.get("ai_provider") or "(auto: first ready, local preferred)"
    print(f"AI providers — default: {default}\n")
    for provider in provider_status():
        mark = "✓" if provider["ready"] else "·"
        eye = "" if provider["vision"] else "  (no vision — chat/journal only)"
        star = "  ← default" if provider["name"] == config.get("ai_provider") else ""
        print(f"  {mark} {provider['name']:<10} {provider['detail']}{eye}{star}")
        print(f"      {provider['note']}")
    print("\nPick one:   file_memory.py models use <provider> [model]")
    print("Try it:     file_memory.py models test [provider]")
    print("Custom endpoint = ANY OpenAI-compatible model, any lab, any country.")
