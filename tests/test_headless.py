"""Headless Posy launch and model requests with synthetic data only."""

from contextlib import redirect_stdout
import io
import json
import os
import sys
import unittest
from unittest.mock import patch

from shrinkray import cloud, nosana
from shrinkray.__main__ import main
from shrinkray.model import ChatModel


class Headless(unittest.TestCase):
    def test_streamed_worker_reports_progress_without_reasoning(self):
        chunks = [{"reasoning": "private"}, {"content": '{"tests":'}, {"content": '"abc"}'}]
        stream = io.BytesIO(b"".join(
            b"data: " + json.dumps({"choices": [{"delta": chunk}]}).encode() + b"\n\n"
            for chunk in chunks
        ) + b"data: [DONE]\n\n")
        stream.headers = {"Content-Type": "text/event-stream; charset=utf-8"}
        progress = []
        model = ChatModel(url=nosana.BASE + "/chat/completions", model="qwen/qwen3.8-27b", key="test")
        with patch("urllib.request.urlopen", return_value=stream) as send:
            self.assertEqual(model.ask("Test", stage="tests", on_progress=progress.append),
                             {"tests": "abc"})
        self.assertEqual(progress[-1], len('{"tests":"abc"}'))
        self.assertTrue(all(isinstance(count, int) for count in progress))
        body = json.loads(send.call_args.args[0].data)
        self.assertTrue(body["stream"])
        self.assertFalse(body["chat_template_kwargs"]["enable_thinking"])

    def test_mutation_targets_are_unique_original_substrings(self):
        from shrinkray.agent import mutation_targets
        source = 'def example():\n    window = "9–11 am"\n    value = 1\n    value = 1\n'
        self.assertEqual(mutation_targets(source, "unittest"), ['window = "9–11 am"'])

    def test_posy_launch_without_interactive_or_billable_steps(self):
        argv = ("shrinkray serve --cloud --nosana --example posy --workers auto "
                "--max-sandboxes 3 --limit 6 --port 8765").split()
        env = dict(
            QWEN_API_KEY="plan-test", NOSANA_API_KEY="worker-test", DAYTONA_API_KEY="box-test",
            SHRINKRAY_QWEN_MODEL="qwen3.7-plus", SHRINKRAY_DAYTONA_API="v0",
        )
        listing = io.BytesIO(json.dumps({"data": [
            {"id": "down", "available": False},
            {"id": "nvidia/nemotron-3-embed-1b", "max_output_tokens": 1},
            {"id": "qwen/qwen3.8-27b"},
        ]}).encode())
        with (
            patch.dict(os.environ, env, clear=True),
            patch.object(sys, "argv", argv),
            patch.object(sys, "stdin", None),
            patch.object(cloud, "setting", side_effect=lambda k: os.getenv(k, "")),
            patch.object(nosana, "setting", return_value=""),
            patch("urllib.request.urlopen", return_value=listing) as send,
            patch("shrinkray.server.serve") as launch,
            patch.object(cloud, "doctor") as doctor,
            patch.object(cloud, "DaytonaRuntime") as runtime,
            redirect_stdout(io.StringIO()) as stdout,
        ):
            self.assertEqual(main(), 0)
        send.assert_called_once()
        request = send.call_args.args[0]
        self.assertEqual(request.full_url, nosana.BASE + "/models")
        self.assertEqual(request.get_method(), "GET")
        self.assertNotIn("Authorization", request.headers)
        doctor.assert_not_called()
        runtime.assert_not_called()
        _, source, args = launch.call_args.args
        self.assertEqual(source.name, "Posy")
        self.assertTrue(args.qwen and args.daytona and args.nosana)
        self.assertFalse(args.verify or args.alook or args.open)
        self.assertEqual((args.workers, args.max_sandboxes, args.limit, args.port), ("auto", 3, 6, 8765))
        self.assertEqual(args.worker_labels, ["qwen/qwen3.8-27b"])
        self.assertEqual(args.model_label, "qwen3.7-plus")
        self.assertIn("Daytona v0", stdout.getvalue())
        for key in ("plan-test", "worker-test", "box-test"):
            self.assertNotIn(key, stdout.getvalue())

    def test_explicit_workers_and_non_chat_models(self):
        models = {
            "vendor/EMBEDDING-2": {},
            "vendor/model": {"max_output_tokens": "1"},
            "vendor/reranker-v2": {},
        }
        with (
            patch.object(nosana, "catalog", return_value=models),
            patch.object(nosana, "credential", return_value="test-key"),
            patch.object(nosana, "setting", return_value=""),
            patch.object(sys, "stdin", None),
        ):
            with self.assertRaisesRegex(ValueError, "No Nosana chat models"):
                nosana.configured()
            models.update({"first": {}, "second": {"max_output_tokens": 4096}})
            self.assertEqual(nosana.configured()[0].model, "first")
            self.assertEqual(nosana.configured(["second"])[0].model, "second")
            with self.assertRaisesRegex(ValueError, "cannot generate chat"):
                nosana.configured(["first", "vendor/EMBEDDING-2"])

    def test_direct_json_is_limited_to_qwen_planner(self):
        for url in (cloud.QWEN_URL, nosana.BASE + "/chat/completions"):
            model = ChatModel(url=url, model="qwen3.7-plus", key="test-key")
            response = io.BytesIO(b'{"choices":[{"message":{"content":"{}"}}]}')
            with patch("urllib.request.urlopen", return_value=response) as send:
                self.assertEqual(model.ask("Select tasks.", candidates=[]), {})
            request = send.call_args.args[0]
            self.assertEqual(request.get_header("Authorization"), "Bearer test-key")
            self.assertNotIn("Authorization", request.headers)
            self.assertNotIn(b"test-key", request.data)
            body = json.loads(request.data)
            if url == cloud.QWEN_URL:
                self.assertIs(body["enable_thinking"], False)
                self.assertEqual(body["response_format"], {"type": "json_object"})
            else:
                self.assertNotIn("enable_thinking", body)
                self.assertNotIn("response_format", body)
