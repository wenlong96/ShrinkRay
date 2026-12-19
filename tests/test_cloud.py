"""Local integration exercises. No network calls or cloud credentials required."""

import hashlib
import io
import json
import os
import shutil
import subprocess
import tarfile
import tempfile
import unittest
from contextlib import nullcontext, redirect_stdout
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
from unittest.mock import patch
import sys
import inspect
import importlib.util

from shrinkray import cloud
from shrinkray.agent import AgentEngine
from shrinkray.repo import Source
from shrinkray.__main__ import main


class TestCloud(unittest.TestCase):
    def setUp(self):
        self.jobs = []
        self.parent = tempfile.TemporaryDirectory()
        self.addCleanup(self.parent.cleanup)
        # These mocks implement the v2 contract, independent of local sponsor settings.
        self.enterContext(patch.object(cloud, "daytona_api", return_value="v2"))
        self.enterContext(patch.object(cloud, "ENV_PATH", Path(self.parent.name) / ".env"))
        self.enterContext(patch.dict(os.environ, SHRINKRAY_QWEN_MODEL=cloud.DEFAULT_MODEL))
        self.fail_upload = False

    def client(self, key):
        self.assertEqual(key, "daytona-demo")
        return nullcontext(SimpleNamespace(v2=SimpleNamespace(create=self.create)))

    def create(self, image, **options):
        self.assertEqual(options["network_policy"], {"block_all": True})
        self.assertEqual(options["lifecycle_policy"]["on_timeout"], "delete")
        self.assertIs(options["persistent"], False)
        job = SimpleNamespace(
            id="sb-" + str(len(self.jobs)), state="started", deleted=False
        )
        self.jobs.append(job)
        host = Path(tempfile.mkdtemp(dir=self.parent.name)).resolve()
        child_env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "TEMP", "TMP") if k in os.environ}

        def local(path):
            # Keep the remote POSIX namespace separate from the host filesystem.
            parts = PurePosixPath(path).relative_to("/tmp").parts
            dest = host.joinpath(*parts).resolve()
            self.assertIn(host, dest.parents)
            return dest

        def mkdir(path):
            self.assertTrue(path.startswith("/tmp/sr-"))
            if not hasattr(job, "root"):
                job.root = path
                job.stages = []
                job.bundles = 0
            else:
                self.assertEqual(str(PurePosixPath(path).parent), job.root)
                job.stages.append(path)
            local(path).mkdir(mode=0o700)

        def upload(path, data, *, atomic=False):
            if atomic:
                tmp = local(path + ".tmp")
                tmp.write_bytes(data)
                tmp.replace(local(path))
                return
            if self.fail_upload:
                raise OSError("upload interrupted")
            if path.endswith(".tar.gz"):
                job.bundles += 1
            dest = local(path)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)

        def run(*, argv, cwd, env, execution_timeout, timeout):
            self.assertTrue(cwd == job.root or cwd in job.stages)
            self.assertNotIn("QWEN_API_KEY", env)
            self.assertNotIn("DAYTONA_API_KEY", env)
            # Emulate only the Linux helpers used for staging. Run Python for real.
            def done(output=""):
                return SimpleNamespace(output=output, stdout=output, stderr="", exit_code=0, reason="exited")

            if argv[0] == "sha256sum":
                return done(hashlib.sha256(local(argv[1]).read_bytes()).hexdigest() + "  " + argv[1])
            if argv[0] == "tar":
                self.assertEqual(argv, ["tar", "-xzf", job.root + ".tar.gz", "-C", cwd])
                with tarfile.open(local(argv[2]), "r:gz") as bundle:
                    for entry in bundle:
                        self.assertTrue(entry.isfile())
                        upload(cwd + "/" + cloud.safe(entry.name), bundle.extractfile(entry).read())
                return done()
            if argv[:3] == ["rm", "-rf", "--"]:
                self.assertIn(argv[3], job.stages)
                shutil.rmtree(local(argv[3]))
                return done()
            if argv[:3] == ["rm", "-f", "--"]:
                local(cwd + "/" + cloud.safe(argv[3])).unlink(missing_ok=True)
                return done()
            self.assertEqual(argv[0], "python3")
            env["PYTHONPATH"] = os.pathsep.join(str(local(p)) for p in env["PYTHONPATH"].split(":"))
            proc = subprocess.run(
                [sys.executable, *argv[1:]],
                cwd=local(cwd),
                env={**child_env, **env},
                capture_output=True,
                text=True,
                timeout=execution_timeout,
            )
            return SimpleNamespace(
                output=proc.stdout + proc.stderr,
                stdout=proc.stdout,
                stderr=proc.stderr,
                exit_code=proc.returncode,
                reason="exited",
            )

        def read(path, *, max_response_bytes):
            data = local(path).read_bytes()
            self.assertLessEqual(len(data), max_response_bytes)
            return data

        def start(*, argv, cwd, execution_timeout):
            self.assertEqual(cwd, job.root)
            self.assertEqual(argv, ["python3", "-I", "-B", "worker.pyz"])
            self.assertNotIn("secret-worker", (local(job.root) / "agent.json").read_text())
            job.proc = subprocess.Popen(
                [sys.executable, *argv[1:]], cwd=local(cwd), env=child_env
            )
            return SimpleNamespace(
                id=str(job.proc.pid),
                get=lambda: SimpleNamespace(exited_at=job.proc.poll()),
            )

        def delete(timeout):
            if hasattr(job, "proc"):
                try:
                    job.proc.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    job.proc.kill()
                    job.proc.wait()
            shutil.rmtree(local(job.root))
            local(job.root + ".tar.gz").unlink(missing_ok=True)
            job.deleted = True

        job.fs = SimpleNamespace(mkdir=mkdir, write_bytes=upload, read_bytes=read)
        job.process = SimpleNamespace(run=run, start=start)
        job.delete = delete
        return job

    def test_doctor_cloud(self):
        real = cloud.DaytonaRuntime

        def runtime(*args):
            return real(*args, factory=self.client)

        def reply(req, timeout):
            self.assertEqual(req.full_url, cloud.QWEN_URL)
            self.assertEqual(req.get_header("Authorization"), "Bearer mock-qwen")
            self.assertEqual(json.loads(req.data)["model"], "qwen3-coder-flash")
            return io.BytesIO(
                json.dumps(
                    {"choices": [{"message": {"content": '{"ready":true}'}}]}
                ).encode()
            )

        with patch.dict(
            os.environ,
            {"DAYTONA_API_KEY": "daytona-demo", "QWEN_API_KEY": "mock-qwen"},
            clear=False,
        ), patch.object(sys, "argv", ["shrinkray", "doctor", "--cloud"]), patch(
            "shrinkray.cloud.DaytonaRuntime", runtime
        ), patch(
            "urllib.request.urlopen", side_effect=reply
        ), redirect_stdout(
            io.StringIO()
        ) as output:
            self.assertEqual(main(), 0)
        self.assertEqual(output.getvalue().count("PASS"), 2)
        self.assertNotIn("mock-qwen", output.getvalue())
        self.assertTrue(self.jobs[0].deleted)

    def test_cleanup_after_failed_upload(self):
        self.fail_upload = True
        with self.assertRaises(OSError), cloud.DaytonaRuntime(
            "daytona-demo", factory=self.client
        ).open({"main.py": b""}):
            self.fail("must not run")
        self.assertTrue(self.jobs[0].deleted)

    def test_secret_and_traversal_rejected_before_create(self):
        for bad in ["api/.env", "../path", "/path", "api/service.key"]:
            with self.assertRaises(ValueError), cloud.DaytonaRuntime(
                "daytona-demo", factory=self.client
            ).open({bad: b""}):
                self.fail("must not run")
        self.assertFalse(self.jobs)

    def test_remote_workflow(self):
        class Model:
            def prioritize(self, items, source):
                return items

            def ask(self, prompt, **data):
                if data["stage"] == "tests":
                    tag = data["marker"]
                    return {
                        "tests": f"""import unittest
from calc import increment
class TestCalc(unittest.TestCase):
    def test_{tag}_zero(self):
        self.assertEqual(increment(0),1)
    def test_{tag}_positive(self):
        self.assertEqual(increment(8),9)
""",
                        "mutation": {"find": "n + 1", "replace": "n + 2"},
                    }
                return {
                    "find": "value = n + 1\n    return value",
                    "replace": "return n + 1",
                }

        src = Source(
            "test",
            "HEAD",
            {"calc.py": b"def increment(n):\n    value = n + 1\n    return value\n"},
        )
        result = AgentEngine(
            src,
            self.parent.name,
            runtime=cloud.DaytonaRuntime("daytona-demo", factory=self.client),
            model=Model(),
        ).run()
        self.assertEqual(
            result["accepted"],
            1,
            result.get("error") or result["tasks"]["T01"]["message"],
        )
        self.assertEqual(len(result["sandboxes"]), 2)
        self.assertEqual(result["peak_sandboxes"], 2)
        self.assertEqual(result["integration_sandbox"], self.jobs[0].id)
        self.assertEqual(result["tasks"]["T01"]["sandbox_id"], self.jobs[1].id)
        self.assertEqual([j.bundles for j in self.jobs], [1, 1])
        self.assertEqual([len(j.stages) for j in self.jobs], [2, 3])
        self.assertTrue(all(j.deleted for j in self.jobs))
        self.assertEqual(
            {v["owner"] for v in result["sandboxes"].values()}, {"T01", "SYS"}
        )

    def test_parallel_task_sessions_and_retries(self):
        import threading
        from shrinkray.model import ChatModel

        model = ChatModel.__new__(ChatModel)
        gate = threading.Barrier(3, timeout=15)

        def respond(prompt, **data):
            if "candidates" in data:
                self.assertIn("workers", prompt)
                return {
                    "workers": 3,
                    "tasks": [
                        {"id": r["id"], "objective": "Inline result"}
                        for r in data["candidates"]
                    ],
                }
            module = data["path"].removesuffix(".py")
            if data["stage"] == "tests":
                if module in ("item0", "item1", "item2") and not data["feedback"]:
                    gate.wait()
                tag = data["marker"]
                return {
                    "tests": f"""import unittest
from pathlib import Path
from {module} import total
class TestValue(unittest.TestCase):
    def test_{tag}_zero(self):
        self.assertEqual(total(0),1)
    def test_{tag}_one(self):
        flag=Path('{module}.flag')
        self.assertFalse(flag.exists())
        flag.touch()
        self.assertEqual(total(1),2)
""",
                    "mutation": {"find": "n + 1", "replace": "n + 3"},
                }
            bad = module == "item0" and not data["previous_failure"]
            return {
                "find": "value = n + 1\n    return value",
                "replace": "return n + 4" if bad else "return n + 1",
            }

        model.ask = respond
        src = Source(
            "six",
            "HEAD",
            {
                f"item{i}.py": b"def total(n):\n    value = n + 1\n    return value\n"
                for i in range(6)
            },
        )
        state = AgentEngine(
            src,
            self.parent.name,
            model=model,
            workers="auto",
            max_sandboxes=6,
            runtime=cloud.DaytonaRuntime("daytona-demo", factory=self.client),
        ).run()
        self.assertEqual(
            state["accepted"], 6, [t["message"] for t in state["tasks"].values()]
        )
        self.assertEqual(state["workers"], 3)
        self.assertEqual(len(state["sandboxes"]), 7)
        self.assertEqual(state["peak_sandboxes"], 4)
        self.assertEqual(len(state["tasks"]["T01"]["attempts"]), 2)
        self.assertEqual(len({r["sandbox_id"] for r in state["tasks"].values()}), 6)
        self.assertTrue(all(job.deleted and job.bundles == 1 for job in self.jobs))
        self.assertEqual(len(self.jobs[0].stages), 7)
        self.assertEqual(sum(len(job.stages) for job in self.jobs[1:]), 19)

    def test_planner_sizing(self):
        from shrinkray.model import ChatModel

        src = Source(
            "capacity",
            "HEAD",
            {f"m{i}.py": b"def foo():\n    return 1\n" for i in range(4)},
        )
        for proposal, limit, expected in [
            (1, 4, 1),
            (99, 4, 3),
            (3, 2, 2),
            (-2, 4, 3),
            (None, 4, 3),
            ("2", 4, 3),
            (True, 4, 3),
        ]:
            with self.subTest(proposal=proposal, limit=limit):
                model = ChatModel.__new__(ChatModel)
                model.ask = lambda *args, **kw: {
                    "workers": proposal,
                    "tasks": [
                        {"id": r["id"], "objective": "simplify"}
                        for r in kw["candidates"]
                    ],
                }
                engine = AgentEngine(
                    src, self.parent.name, limit=limit, max_sandboxes=3, model=model
                )
                with patch.object(engine, "execute_tasks") as launch:
                    state = engine.run()
                launch.assert_called_once()
                self.assertEqual(state["workers"], expected)

    def test_one_worker_cannot_recycle_three_creations(self):
        from shrinkray.engine import Engine
        from shrinkray.repo import demo

        engine = Engine(
            demo(),
            self.parent.name,
            workers=1,
            max_sandboxes=3,
            limit=6,
            runtime=cloud.DaytonaRuntime("daytona-demo", factory=self.client),
        )
        state = engine.run()
        self.assertEqual(state["status"], "Complete", state.get("error"))
        self.assertEqual(state["accepted"], 3)
        self.assertEqual(state["deferred"], 3)
        self.assertEqual(state["sandbox_requests"], 3)
        self.assertEqual(state["task_sandboxes_created"], 3)
        self.assertEqual(state["peak_sandboxes"], 2)
        self.assertEqual(len(self.jobs), 4)
        self.assertTrue(all(j.deleted for j in self.jobs))
        self.assertEqual(
            {t["worker"] for t in state["tasks"].values() if "worker" in t}, {1}
        )
        self.assertEqual(
            sum(t["stage"] == "Deferred" for t in state["tasks"].values()), 3
        )
        self.assertEqual(
            len(
                {t["sandbox_id"] for t in state["tasks"].values() if "sandbox_id" in t}
            ),
            3,
        )

    def test_parallel_dispatch_never_overspends(self):
        from shrinkray.engine import Engine
        from shrinkray.repo import demo

        state = Engine(
            demo(),
            self.parent.name,
            workers=8,
            max_sandboxes=3,
            limit=7,
            runtime=cloud.DaytonaRuntime("daytona-demo", factory=self.client),
        ).run()
        self.assertEqual(state["accepted"], 3, state.get("error"))
        self.assertEqual(state["deferred"], 4)
        self.assertEqual(len(self.jobs), 4)
        self.assertEqual(state["sandbox_requests"], 3)

    def test_creation_guard_is_atomic(self):
        from concurrent.futures import ThreadPoolExecutor

        ledger = cloud.CreationBudget(3)

        def attempt(_):
            try:
                return ledger.reserve()
            except cloud.BudgetExhausted:
                return 0

        with ThreadPoolExecutor(12) as pool:
            claims = list(pool.map(attempt, range(50)))
        self.assertEqual(sorted(filter(None, claims)), [1, 2, 3])
        ledger.reserve(integration=True)
        with self.assertRaises(cloud.BudgetExhausted):
            ledger.reserve(integration=True)
        with self.assertRaises(cloud.BudgetExhausted):
            ledger.reserve()

    def test_create_timeout_never_refunds(self):
        calls = []

        def fail(*args, **kwargs):
            calls.append(True)
            raise TimeoutError("Unknown outcome")

        runtime = cloud.DaytonaRuntime(
            "mock",
            factory=lambda key: nullcontext(
                SimpleNamespace(v2=SimpleNamespace(create=fail))
            ),
        )
        runtime.budget = cloud.CreationBudget(1)
        with self.assertRaises(TimeoutError), runtime.session({}):
            self.fail("request timed out")
        with self.assertRaises(cloud.BudgetExhausted), runtime.session({}):
            self.fail("exhausted")
        self.assertEqual(len(calls), 1)

    def test_runtime_creation_limit_after_deletion(self):
        runtime = cloud.DaytonaRuntime("daytona-demo", factory=self.client)
        runtime.budget = cloud.CreationBudget(1)
        with runtime.session({}):
            pass
        self.assertTrue(self.jobs[0].deleted)
        with self.assertRaises(cloud.BudgetExhausted), runtime.session({}):
            self.fail("should not create a second sandbox")
        with runtime.session({}, integration=True):
            pass
        self.assertEqual(len(self.jobs), 2)

    def test_empty_plan_has_no_sandboxes(self):
        from shrinkray.model import ChatModel

        model = ChatModel.__new__(ChatModel)
        model.ask = lambda *args, **kw: {"workers": 3, "tasks": []}
        src = Source("empty", "HEAD", {"x.py": b"def foo():\n    return 1\n"})
        result = AgentEngine(
            src,
            self.parent.name,
            model=model,
            runtime=cloud.DaytonaRuntime("daytona-demo", factory=self.client),
        ).run()
        self.assertEqual(
            (result["status"], result["workers"], len(self.jobs)), ("Complete", 0, 0)
        )

    @unittest.skipUnless(
        importlib.util.find_spec("daytona"),
        "Install requirements-daytona.txt for SDK checks",
    )
    def test_sdk_contract(self):
        import httpx
        from daytona.v2 import FileSystemService, ProcessService, Sandbox

        inspect.signature(ProcessService.start).bind(
            None,
            argv=["python3", "-I", "worker.pyz"],
            cwd="/tmp/x",
            execution_timeout=1200,
        )
        inspect.signature(FileSystemService.read_bytes).bind(
            None, "/tmp/out", max_response_bytes=4000000
        )
        inspect.signature(FileSystemService.write_bytes).bind(
            None, "/tmp/reply", b"{}", atomic=True
        )
        inspect.signature(FileSystemService.mkdir).bind(None, "/tmp/x")
        inspect.signature(FileSystemService.write_bytes).bind(None, "/tmp/x/y", b"test")
        inspect.signature(ProcessService.run).bind(
            None,
            argv=["python3"],
            env={},
            cwd="/tmp/x",
            execution_timeout=30,
            timeout=45,
        )
        inspect.signature(Sandbox.delete).bind(None, timeout=60)
        requests = []

        async def intercept(self, request, **kwargs):
            requests.append(json.loads(request.content))
            return httpx.Response(
                403,
                request=request,
                json={"code": "FORBIDDEN", "message": "offline test"},
            )

        with patch.dict(os.environ, {}, clear=True), patch.object(
            httpx.AsyncClient, "send", intercept
        ):
            from daytona.v2.errors import ForbiddenError

            with self.assertRaises(ForbiddenError), cloud.DaytonaRuntime("dummy").open(
                {}
            ):
                self.fail("expected a mock rejection")
        self.assertEqual(requests[0]["network_policy"], {"block_all": True})
        self.assertEqual(requests[0]["lifecycle_policy"]["on_timeout"], "delete")

    def test_nosana_workers_inside_sandboxes(self):
        from shrinkray.model import ChatModel

        calls = []

        def api(req, timeout):
            body = json.loads(req.data)
            data = json.loads(body["messages"][1]["content"])
            is_plan = "candidates" in data
            service = "qwen" if is_plan else "worker"
            self.assertEqual(
                req.get_header("Authorization"), "Bearer secret-" + service
            )
            self.assertEqual(
                req.full_url,
                (
                    cloud.QWEN_URL
                    if is_plan
                    else "https://inference.nosana.com/v1/chat/completions"
                ),
            )
            calls.append((body["model"], data.get("stage", "plan")))
            if is_plan:
                payload = {
                    "workers": 2,
                    "tasks": [
                        dict(id=t["id"], objective="Fold temporary")
                        for t in data["candidates"]
                    ],
                }
            elif data["stage"] == "tests":
                tag = data["marker"]
                stem = Path(data["path"]).stem
                payload = {
                    "tests": f"""import unittest
from {stem} import increment
class TestCalc(unittest.TestCase):
    def test_{tag}_zero(self):
        self.assertEqual(increment(0),1)
    def test_{tag}_positive(self):
        self.assertEqual(increment(8),9)
""",
                    "mutation": {"find": "n + 1", "replace": "n + 2"},
                }
            else:
                payload = {
                    "replacement_source": "def increment(n):\n    return n + "
                    + ("1" if data["previous_failure"] else "3")
                    + "\n"
                }
            return io.BytesIO(
                json.dumps(
                    {"choices": [{"message": {"content": json.dumps(payload)}}]}
                ).encode()
            )

        src = Source(
            "calc",
            "HEAD",
            {
                f"calc{i}.py": b"def increment(n):\n    value = n + 1\n    return value\n"
                for i in range(4)
            },
        )
        planner = ChatModel(url=cloud.QWEN_URL, key="secret-qwen", model="planner")
        models = [
            ChatModel(
                url="https://inference.nosana.com/v1/chat/completions",
                key="secret-worker",
                model=m,
            )
            for m in ["open-a", "open-b"]
        ]
        with patch("urllib.request.urlopen", side_effect=api):
            result = AgentEngine(
                src,
                self.parent.name,
                model=planner,
                worker_models=models,
                runtime=cloud.DaytonaRuntime("daytona-demo", factory=self.client),
                max_sandboxes=3,
            ).run()
        self.assertEqual(
            result["accepted"], 3, [t["message"] for t in result["tasks"].values()]
        )
        self.assertEqual(result["workers"], 2)
        self.assertEqual(result["deferred"], 1)
        self.assertEqual(result["passed"], 6)
        self.assertEqual(len(self.jobs), 4)
        self.assertEqual(sum(hasattr(j, "proc") for j in self.jobs), 3)
        self.assertTrue(all(j.deleted for j in self.jobs))
        self.assertEqual(calls.count(("planner", "plan")), 1)
        self.assertEqual(calls.count(("open-a", "tests")), 2)
        self.assertEqual(calls.count(("open-b", "refactor")), 2)
        self.assertNotIn("secret-", json.dumps(result))
        self.assertEqual(len(calls), 10)
        for task in list(result["tasks"].values())[:3]:
            self.assertTrue(task["caught_by"])
            self.assertEqual(task["inference_calls"], 3)
            self.assertTrue(task["worker_process"])
            self.assertEqual(task["agent_location"], "Daytona")
