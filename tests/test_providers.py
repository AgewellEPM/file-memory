#!/usr/bin/env python3
"""Local (Ollama) metadata provider and the universal provider layer."""

from __future__ import annotations

import argparse
import io
import json
import os
import sys
import unittest
from unittest import mock
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_DIR))

from _helpers import BaseDirTestCase, _NO_PROVIDER_ENV  # noqa: E402
import file_memory_ai  # noqa: E402
import file_memory_providers as providers  # noqa: E402
from file_memory_ai import infer_file_metadata  # noqa: E402


class TestLocalAiProvider(BaseDirTestCase):
    GOOD_JSON = json.dumps(
        {"summary": "test doc", "why": "testing", "category": "Documents",
         "tags": ["test"], "importance": 2}
    )

    def test_provider_local_never_calls_gemini(self) -> None:
        path = self.make_file("doc.txt")
        with mock.patch.object(
            file_memory_ai, "_call_ollama_generate", return_value=self.GOOD_JSON
        ), mock.patch.object(
            file_memory_ai, "_ollama_list_models",
            return_value=[{"name": "qwen3-vl:4b-instruct", "details": {"families": ["qwen3vl"]}}],
        ), mock.patch.object(file_memory_ai, "_call_gemini") as gemini:
            meta = infer_file_metadata(path, origin_hint="t", provider="local")
        self.assertEqual(meta.summary, "test doc")
        gemini.assert_not_called()

    def test_auto_without_model_prefers_local(self) -> None:
        import file_memory_providers

        path = self.make_file("doc.txt")
        with mock.patch.object(
            file_memory_ai, "_call_ollama_generate", return_value=self.GOOD_JSON
        ), mock.patch.object(
            file_memory_ai, "_ollama_list_models",
            return_value=[{"name": "qwen3-vl:4b-instruct", "details": {"families": ["qwen3vl"]}}],
        ), mock.patch.object(
            file_memory_providers, "_has_cli", return_value=False
        ), mock.patch.dict(os.environ, _NO_PROVIDER_ENV), \
                mock.patch.object(file_memory_ai, "_call_gemini") as gemini:
            meta = infer_file_metadata(path, origin_hint="t", provider="auto")
        self.assertEqual(meta.summary, "test doc")
        gemini.assert_not_called()

    def test_explicit_gemini_provider_uses_gemini(self) -> None:
        path = self.make_file("doc.txt")
        with mock.patch.object(
            file_memory_ai, "_call_gemini", return_value=self.GOOD_JSON
        ) as gemini:
            meta = infer_file_metadata(path, origin_hint="t", provider="gemini")
        self.assertEqual(meta.summary, "test doc")
        gemini.assert_called()

    def test_vision_model_selection(self) -> None:
        models = [
            {"name": "qwen2.5-coder:7b", "details": {"families": ["qwen2"]}},
            {"name": "qwen3-vl:4b-instruct", "details": {"families": ["qwen3vl"]}},
        ]
        picked = file_memory_ai._pick_local_metadata_model(models, needs_vision=True)
        self.assertEqual(picked, "qwen3-vl:4b-instruct")
        self.assertIsNone(
            file_memory_ai._pick_local_metadata_model(models[:1], needs_vision=True)
        )

    def test_ai_provider_flags_wired(self) -> None:
        from file_memory_cli import build_parser

        parser = build_parser()
        self.assertEqual(
            parser.parse_args(["watch", "--ai-provider", "local"]).ai_provider, "local"
        )
        self.assertEqual(parser.parse_args(["organize"]).ai_provider, "auto")
        self.assertEqual(parser.parse_args(["agent", "install"]).ai_provider, "local")


class TestUniversalProviders(BaseDirTestCase):
    def test_registry_covers_all_promised_labs(self) -> None:
        # Per-name pin: the universality promise is these exact providers.
        promised = ["local", "claude", "openai", "gemini", "grok",
                    "deepseek", "qwen", "kimi", "glm", "anthropic", "custom"]
        for name in promised:
            with self.subTest(provider=name):
                self.assertIn(name, providers.PROVIDER_ORDER)

    def test_openai_compat_entries_are_complete(self) -> None:
        for name, spec in providers.OPENAI_COMPAT.items():
            with self.subTest(provider=name):
                self.assertTrue("url" in spec or "url_env" in spec)
                self.assertIn("key_env", spec)
                self.assertIn("model", spec)
                self.assertIn("vision", spec)

    def test_explicit_provider_is_honored_alone(self) -> None:
        self.assertEqual(providers.resolve_chain("grok"), ["grok"])
        self.assertEqual(providers.resolve_chain("kimi"), ["kimi"])

    def test_vision_need_drops_text_only_providers(self) -> None:
        env = dict(_NO_PROVIDER_ENV, DEEPSEEK_API_KEY="x", DASHSCOPE_API_KEY="y")
        with mock.patch.dict(os.environ, env), \
                mock.patch.object(providers, "_has_cli", return_value=False), \
                mock.patch("file_memory_ai._ollama_list_models", return_value=[]):
            no_vision = providers.resolve_chain(needs_vision=False)
            with_vision = providers.resolve_chain(needs_vision=True)
        self.assertEqual(no_vision, ["deepseek", "qwen"])
        self.assertEqual(with_vision, ["qwen"], "text-only deepseek must be skipped for images")

    def test_saved_default_leads_the_chain(self) -> None:
        from file_memory_config import save_config_value

        save_config_value("ai_provider", "qwen")
        env = dict(_NO_PROVIDER_ENV, DEEPSEEK_API_KEY="x", DASHSCOPE_API_KEY="y")
        with mock.patch.dict(os.environ, env), \
                mock.patch.object(providers, "_has_cli", return_value=False), \
                mock.patch("file_memory_ai._ollama_list_models", return_value=[]):
            chain = providers.resolve_chain()
        self.assertEqual(chain[0], "qwen")

    def test_models_use_persists_config(self) -> None:
        from file_memory_config import load_config

        with mock.patch("sys.stdout", io.StringIO()):
            providers.cmd_models(argparse.Namespace(action="use", provider="grok", model="grok-4"))
        config = load_config()
        self.assertEqual(config["ai_provider"], "grok")
        self.assertEqual(config["ai_model"], "grok-4")

    def test_models_use_rejects_unknown_provider(self) -> None:
        with self.assertRaises(ValueError):
            providers.cmd_models(argparse.Namespace(action="use", provider="skynet", model=None))

    def test_image_payload_uses_data_url(self) -> None:
        messages = providers._openai_messages_with_image("look", "QUJD", "image/png")
        image_part = messages[0]["content"][1]
        self.assertEqual(image_part["image_url"]["url"], "data:image/png;base64,QUJD")

    def test_models_status_renders_without_network_surprises(self) -> None:
        with mock.patch("file_memory_ai._ollama_list_models", return_value=[]), \
                mock.patch.object(providers, "_has_cli", return_value=False), \
                mock.patch.dict(os.environ, _NO_PROVIDER_ENV), \
                mock.patch("sys.stdout", io.StringIO()) as stdout:
            providers.cmd_models(argparse.Namespace(action="status", provider=None, model=None))
        out = stdout.getvalue()
        for name in providers.PROVIDER_ORDER:
            self.assertIn(name, out)
        self.assertIn("no vision", out)  # deepseek honesty marker

    def test_explicit_model_binds_to_chain_head_only(self) -> None:
        # Review finding: an explicit model must never poison fallback
        # providers with a foreign model name.
        calls = {}

        def fake_generate(model, prompt, images):
            calls["local_model"] = model
            return None  # local fails; chain moves on

        def fake_gemini(parts, model=None):
            calls["gemini_model"] = model
            return json.dumps({"summary": "ok"})

        env = dict(_NO_PROVIDER_ENV, GEMINI_API_KEY="k")
        with mock.patch("file_memory_ai._call_ollama_generate", side_effect=fake_generate), \
                mock.patch("file_memory_ai._ollama_list_models",
                           return_value=[{"name": "qwen3-vl:4b", "details": {"families": ["qwen3vl"]}}]), \
                mock.patch("file_memory_ai._call_gemini", side_effect=fake_gemini), \
                mock.patch.object(providers, "_has_cli", return_value=False), \
                mock.patch.dict(os.environ, env), \
                mock.patch.object(providers, "_ready_cache", (0.0, set())):
            text, used = providers.complete_text("p", provider="auto", model="my-ollama-model")
        self.assertEqual(calls["local_model"], "my-ollama-model")
        self.assertIsNone(calls["gemini_model"], "fallback must NOT receive the local model name")
        self.assertEqual(used, "gemini")

    def test_saved_ai_model_is_actually_used(self) -> None:
        # Review finding: `models use grok grok-4` saved ai_model but nothing
        # read it back.
        from file_memory_config import save_config_value

        save_config_value("ai_provider", "gemini")
        save_config_value("ai_model", "gemini-ultra-test")
        seen = {}

        def fake_gemini(parts, model=None):
            seen["model"] = model
            return json.dumps({"summary": "ok"})

        with mock.patch("file_memory_ai._call_gemini", side_effect=fake_gemini):
            providers.complete_text("p", provider="gemini")
        self.assertEqual(seen["model"], "gemini-ultra-test")

    def test_unavailable_configured_default_warns(self) -> None:
        from file_memory_config import save_config_value

        save_config_value("ai_provider", "kimi")  # no key in env
        stderr = io.StringIO()
        with mock.patch.object(providers, "_has_cli", return_value=False), \
                mock.patch("file_memory_ai._ollama_list_models", return_value=[]), \
                mock.patch.dict(os.environ, _NO_PROVIDER_ENV), \
                mock.patch.object(providers, "_ready_cache", (0.0, set())), \
                mock.patch.object(providers, "_warned_skipped_default", False), \
                mock.patch("sys.stderr", stderr):
            providers.resolve_chain()
        self.assertIn("configured provider 'kimi' is unavailable", stderr.getvalue())

    def test_compat_complete_skips_image_for_text_only_provider(self) -> None:
        with mock.patch.dict(os.environ, {"DEEPSEEK_API_KEY": "x"}), \
                mock.patch.object(providers, "_openai_compat_call") as call:
            result = providers._compat_complete("deepseek", "p", "IMGB64", "image/png", None)
        self.assertIsNone(result)
        call.assert_not_called()

if __name__ == "__main__":
    unittest.main()
