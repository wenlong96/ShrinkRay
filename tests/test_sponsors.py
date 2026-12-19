"""Exercise sponsor boundaries locally. No credits, keys or live connections required."""

import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from contextlib import redirect_stdout, redirect_stderr

from shrinkray import nosana, handoff
from shrinkray.__main__ import main
from shrinkray.model import ChatModel


def provider(req, timeout):
    assert req.full_url == "https://inference.nosana.com/v1/models"
    assert req.get_header("Authorization") == "Bearer fake-nosana"
    return io.BytesIO(
        b'{"data":[{"id":"small","available":false},{"id":"coder-a","available":true},{"id":"coder-b"}]}'
    )


class Providers(unittest.TestCase):
    def setUp(self):
        env = patch.dict(
            os.environ,
            dict(
                QWEN_API_KEY="fake-plan",
                DAYTONA_API_KEY="fake-daytona",
                NOSANA_API_KEY="fake-nosana",
                NOSANA_DEPLOYMENT_KEY="fake-deploy",
            ),
            clear=True,
        )
        env.start()
        self.addCleanup(env.stop)

    def test_live_model_inventory_filter(self):
        with patch("urllib.request.urlopen", side_effect=provider), redirect_stdout(
            io.StringIO()
        ) as output:
            with patch.object(sys, "argv", ["shrinkray", "nosana-models"]):
                self.assertEqual(main(), 0)
            self.assertIn("coder-b", output.getvalue())
            self.assertNotIn("small", output.getvalue())
            with self.assertRaisesRegex(ValueError, "Unavailable"):
                nosana.configured(["small"])
            self.assertNotIn("fake-nosana", output.getvalue())

    def test_prompt_selection(self):
        with patch("urllib.request.urlopen", side_effect=provider), patch(
            "sys.stdin.isatty", return_value=True
        ), patch("builtins.input", return_value="coder-b"), redirect_stdout(
            io.StringIO()
        ):
            self.assertEqual(nosana.configured()[0].model, "coder-b")

    def test_dedicated_endpoint_uses_a_distinct_credential(self):
        with patch("urllib.request.urlopen") as send:
            model = nosana.configured(
                ["local-model"], "https://worker.example/v1/chat/completions"
            )[0]
            self.assertEqual(model.key, "fake-deploy")
            self.assertFalse(send.called)
            for address in [
                "http://worker.example/v1/chat/completions",
                "https://user:password@worker.example/v1/chat/completions",
                "https://worker.example/v1",
            ]:
                with self.assertRaises(ValueError):
                    nosana.configured(["abc"], address)

    def test_combined_command_and_preflight(self):
        with tempfile.TemporaryDirectory() as root:
            args = [
                "shrinkray",
                "serve",
                "--example",
                "posy",
                "--verify",
                "--nosana",
                "--nosana-model",
                "coder-a",
                "--nosana-model",
                "coder-b",
                "--alook",
                "--home",
                root,
            ]
            with patch.object(sys, "argv", args), patch(
                "urllib.request.urlopen", side_effect=provider
            ), patch.object(
                ChatModel, "ask", return_value={"ready": True}
            ) as health, patch(
                "shrinkray.server.serve"
            ) as launch, patch(
                "shrinkray.cloud.client"
            ) as client, redirect_stdout(
                io.StringIO()
            ):
                self.assertEqual(main(), 0)
                factory, source, a = launch.call_args.args
                engine = factory()
                self.assertTrue(a.alook and a.daytona and a.qwen)
                self.assertEqual(engine.model.key, "fake-plan")
                self.assertEqual(
                    [m.key for m in engine.worker_models], ["fake-nosana"] * 2
                )
                self.assertEqual(engine.state["worker_models"], ["coder-a", "coder-b"])
                self.assertEqual(engine.runtime.key, "fake-daytona")
                self.assertEqual(engine.max_sandboxes, 3)
                self.assertEqual(health.call_count, 3)
                client.assert_not_called()

    def test_never_fall_back_to_qwen_for_a_missing_model(self):
        with patch.object(
            sys,
            "argv",
            ["shrinkray", "serve", "--nosana", "--nosana-model", "unavailable"],
        ), patch("urllib.request.urlopen", side_effect=provider), patch(
            "shrinkray.server.serve"
        ) as launch, redirect_stdout(
            io.StringIO()
        ), redirect_stderr(
            io.StringIO()
        ):
            with self.assertRaises(SystemExit):
                main()
            launch.assert_not_called()


class ReviewTests(unittest.TestCase):
    def test_review_is_tied_to_run_and_hash(self):
        with tempfile.TemporaryDirectory() as root:
            task = dict(
                id="T01",
                path="internal/private/demo.py",
                stage="Merged",
                test_code="secret",
                diff="secret",
                attempts=[{"log": "secret"}],
            )
            state = dict(
                id="run-id", status="Complete", accepted=1, tasks={"T01": task}
            )
            engine = SimpleNamespace(
                output=Path(root), view=lambda: state, update=state.update
            )
            path = engine.output / "production.patch"
            path.write_bytes(b"change")
            status = handoff.summary(engine)
            self.assertNotIn("secret", json.dumps(status))
            self.assertNotIn("private", json.dumps(status))
            data = dict(
                id="run-id",
                decision="changes",
                sha256=hashlib.sha256(b"change").hexdigest(),
                note="Check dates",
            )
            self.assertEqual(handoff.record(engine, data), data)
            self.assertEqual(
                json.loads((engine.output / "review.json").read_text()), data
            )
            for change in [
                dict(id="unknown"),
                dict(decision="merge"),
                dict(note="X" * 401),
                dict(sha256="bad"),
            ]:
                with self.assertRaises(ValueError):
                    handoff.record(engine, {**data, **change})
            path.write_bytes(b"edited")
            with self.assertRaises(ValueError):
                handoff.record(engine, data)
