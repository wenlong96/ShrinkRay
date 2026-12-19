"""Offline v0 worker relay and runtime checks."""

import os
import shlex
import sys
import unittest
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from shrinkray import cloud


class TestV0(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, SHRINKRAY_DAYTONA_API="v0"))
        self.enterContext(patch.dict(sys.modules, {"daytona.v0": SimpleNamespace(
            CreateSandboxFromSnapshotParams=SimpleNamespace,
            SessionExecuteRequest=SimpleNamespace,
        )}))
        self.api = MagicMock()
        self.raw = self.api.v0.create.return_value
        self.raw.id, self.raw.state = "mock-sb", "started"
        self.runtime = cloud.DaytonaRuntime("mock", factory=lambda key: nullcontext(self.api))

    def test_checkout_and_execution(self):
        with self.runtime.session({"src.py": b"pass"}) as box:
            params = self.api.v0.create.call_args.args[0]
            self.assertTrue(params.ephemeral and params.network_block_all)
            self.assertFalse(params.public)
            self.assertEqual(params.ttl_minutes, 30)
            process = self.raw.process.exec
            process.side_effect = [SimpleNamespace(exit_code=0, result=s) for s in
                                   [box.digest + " file", "", "ok", ""]]
            with self.runtime.open({"src.py": b"pass"}) as checkout:
                code = "print('ok'); # $HOME"
                self.assertEqual(checkout.python(["-c", code]).output, "ok")
                call = process.call_args
                self.assertEqual(shlex.split(call.args[0])[:4], ["python3", "-B", "-c", code])
                self.assertEqual(call.kwargs["cwd"], checkout.root)
                self.assertNotIn("DAYTONA_API_KEY", call.kwargs["env"])
        self.raw.delete.assert_called_once_with(timeout=60, wait=True)
        self.assertEqual(self.runtime.budget.used, 1)
        self.api.v2.create.assert_not_called()

    def test_relay(self):
        with self.runtime.session({}) as box:
            proc, fs = self.raw.process, self.raw.fs
            proc.execute_session_command.return_value.cmd_id = "cmd"
            handle = box.sandbox.process.start(
                argv=["python3", "-I", "worker.pyz"], cwd=box.root, execution_timeout=100,
            )
            req = proc.execute_session_command.call_args.args[1]
            self.assertTrue(req.run_async)
            self.assertIn(box.root, req.command)
            self.assertIn("timeout -k 5 100", req.command)
            self.assertEqual(handle.id, "cmd")
            proc.get_session_command.return_value.exit_code = None
            self.assertIsNone(handle.get().exited_at)
            proc.get_session_command.return_value.exit_code = 0
            self.assertIsNotNone(handle.get().exited_at)
            box.sandbox.fs.write_bytes("/tmp/reply", b"{}", atomic=True)
            tmp = fs.upload_file.call_args.args[1]
            self.assertNotEqual(tmp, "/tmp/reply")
            fs.move_files.assert_called_once_with(tmp, "/tmp/reply", request_timeout=30)
            fs.download_file_stream.return_value = [b"{", b"}"]
            self.assertEqual(box.sandbox.fs.read_bytes("out", max_response_bytes=2), b"{}")
            with self.assertRaises(RuntimeError):
                box.sandbox.fs.read_bytes("out", max_response_bytes=1)

    def test_failure_cleans_up_and_redacts(self):
        self.raw.fs.upload_file.side_effect = OSError("private-data")
        with self.assertRaisesRegex(RuntimeError, "upload") as exc, self.runtime.session({}):
            self.fail("expected upload failure")
        self.assertNotIn("private-data", str(exc.exception))
        self.raw.delete.assert_called_once_with(timeout=60, wait=True)

    def test_missing_or_malformed_key_without_console(self):
        with patch.object(sys, "stdin", None), patch.object(cloud, "setting", return_value=""):
            with self.assertRaisesRegex(ValueError, "Missing"):
                cloud.credential("DAYTONA_API_KEY")
        with patch.object(cloud, "setting", return_value="secret\nvalue"):
            with self.assertRaisesRegex(ValueError, "Malformed") as exc:
                cloud.credential("DAYTONA_API_KEY")
        self.assertNotIn("secret", str(exc.exception))
