"""Read local sponsor settings without contacting any provider."""

import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from shrinkray import cloud, nosana
from shrinkray.repo import example


class SponsorSettings(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / ".env"
        for context in [
            patch.object(cloud, "ENV_PATH", self.path),
            patch.dict(os.environ, {}, clear=True),
        ]:
            context.start()
            self.addCleanup(context.stop)

    def test_template_and_setup(self):
        template = (Path(__file__).resolve().parents[1] / ".env.example").read_text()
        self.assertEqual(
            [l for l in template.splitlines() if l and not l.startswith("#")],
            [
                "QWEN_API_KEY=",
                "SHRINKRAY_QWEN_MODEL=" + cloud.DEFAULT_MODEL,
                "NOSANA_API_KEY=",
                "SHRINKRAY_NOSANA_MODEL=",
                "DAYTONA_API_KEY=",
            ],
        )
        self.path.write_text(
            template.replace("QWEN_API_KEY=", "QWEN_API_KEY='test==#q'")
            .replace("NOSANA_API_KEY=", "NOSANA_API_KEY=demo-n")
            .replace("DAYTONA_API_KEY=", "DAYTONA_API_KEY=demo-d")
            .replace("SHRINKRAY_NOSANA_MODEL=", "SHRINKRAY_NOSANA_MODEL=coder")
        )
        with patch("getpass.getpass", side_effect=AssertionError), patch.object(
            nosana, "catalog", return_value={"coder": {}}
        ) as catalog:
            self.assertEqual(cloud.qwen().model, cloud.DEFAULT_MODEL)
            self.assertEqual(cloud.qwen().key, "test==#q")
            self.assertEqual(cloud.credential("DAYTONA_API_KEY"), "demo-d")
            worker = nosana.configured()[0]
            catalog.assert_called_once_with("demo-n")
            self.assertEqual((worker.model, worker.key), ("coder", "demo-n"))
        self.assertFalse(os.environ)
        for name in ["parcel", "posy"]:
            self.assertNotIn(".env", example(name).files)
        with self.assertRaises(ValueError):
            cloud.archive({".env": b"placeholder"})

    def test_planner_and_worker_model_settings(self):
        self.path.write_text(
            "QWEN_API_KEY=test-q\nSHRINKRAY_QWEN_MODEL=planner-a\n"
            "NOSANA_API_KEY=test-n\nSHRINKRAY_NOSANA_MODEL=coder-a, coder-b\n"
        )
        with patch.object(
            nosana, "catalog", return_value={"coder-a": {}, "coder-b": {}}
        ):
            self.assertEqual(cloud.qwen().model, "planner-a")
            self.assertEqual(
                [m.model for m in nosana.configured()], ["coder-a", "coder-b"]
            )
            self.assertEqual(
                [m.model for m in nosana.configured(["coder-b"])], ["coder-b"]
            )
            os.environ["SHRINKRAY_QWEN_MODEL"] = "shell-planner"
            self.assertEqual(cloud.qwen().model, "shell-planner")

    def test_override_and_prompt(self):
        self.assertEqual(cloud.setting("NOSANA_API_KEY"), "")
        self.path.write_text("QWEN_API_KEY=local\nNOSANA_API_KEY=\n")
        os.environ["QWEN_API_KEY"] = "from-shell"
        self.assertEqual(cloud.qwen().key, "from-shell")
        with patch("sys.stdin.isatty", return_value=True), patch(
            "getpass.getpass", return_value="typed"
        ):
            self.assertEqual(cloud.credential("NOSANA_API_KEY"), "typed")

    def test_bad_quote_is_redacted(self):
        self.path.write_text("NOSANA_API_KEY='sample-secret")
        with self.assertRaises(ValueError) as captured:
            cloud.setting("NOSANA_API_KEY")
        self.assertNotIn("sample-secret", str(captured.exception))
