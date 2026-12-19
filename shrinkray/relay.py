"""Start the real worker in Daytona. Host credentials never enter the worker bundle."""

from __future__ import annotations

from dataclasses import asdict
import hashlib
import io
import json
from pathlib import Path
import time
import zipfile

from . import suites
from .agent import measures, refactor_edit
from .engine import Proposal, write
from .model import ChatModel


def bundle():
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("__main__.py", "from shrinkray.guest import main\nmain()\n")
        for name in (
            "__init__",
            "agent",
            "checks",
            "cloud",
            "engine",
            "guest",
            "model",
            "planner",
            "repo",
            "runtime",
            "suites",
        ):
            archive.write(
                Path(__file__).with_name(name + ".py"), "shrinkray/" + name + ".py"
            )
    return output.getvalue()


def receive(box, handle, seq, deadline):
    fn = box.root + "/out.json"
    next_check = time.monotonic() + 3
    while time.monotonic() < deadline:
        packet = json.loads(box.sandbox.fs.read_bytes(fn, max_response_bytes=4_000_000))
        if packet["seq"] == seq:
            return packet
        if time.monotonic() >= next_check:
            state = handle.get()
            if state.exited_at is not None:
                # Allow for exit between the last read and the process status call.
                packet = json.loads(
                    box.sandbox.fs.read_bytes(fn, max_response_bytes=4_000_000)
                )
                if packet["seq"] == seq:
                    return packet
                raise RuntimeError(
                    "Daytona worker exited early. Check the image has Python 3.10+ and the project dependencies."
                )
            next_check = time.monotonic() + 5
        time.sleep(0.35)
    raise TimeoutError("Daytona worker exceeded task deadline")


# The agent can supply test evidence, never task IDs, stages of integration or filenames for writes.
EVIDENCE = {
    "before",
    "skill",
    "skill_used",
    "test_path",
    "test_code",
    "cases",
    "generated_ids",
    "mutation",
    "mutation_log",
    "caught_by",
    "original_tests",
    "tests_sha256",
    "diff",
    "after",
    "reduction",
    "branch_delta",
    "attempts",
    "summary",
    "lesson",
}
STEPS = {
    "Inspecting",
    "Testing",
    "Mutation",
    "Frozen",
    "Test feedback",
    "Refactoring",
    "Verifying",
    "Verified",
    "Retry",
    "Proposed",
}


def run_agent(engine, task, snapshot, box, model):
    raw = snapshot[task.path]
    src = raw.decode()
    digest = hashlib.sha256(task.path.encode() + raw).hexdigest()[:10]
    test_path = suites.test_name(task.path, digest)
    if test_path in snapshot:
        raise ValueError("Generated test path already exists")
    config = dict(
        task=asdict(task),
        runner=engine.runner,
        timeout=box.timeout,
        baseline=engine.original_suite,
        project_test=engine.project_test,
        skill=engine.skills.get(task.rule),
        digest=box.digest,
    )
    box.put("worker.pyz", bundle())
    box.put("agent.json", json.dumps(config).encode())
    box.put("out.json", b'{"seq":0}')
    timeout = max(1100, 900 + 16 * box.timeout)
    handle = box.sandbox.process.start(
        argv=["python3", "-I", "-B", "worker.pyz"],
        cwd=box.root,
        execution_timeout=timeout,
    )
    deadline = time.monotonic() + timeout
    engine.event(
        task,
        "Inspecting",
        "Agent running in Daytona",
        agent_location="Daytona",
        worker_process=handle.id,
    )
    frozen = None
    test_answer = None
    change = None
    counts = {"tests": 0, "refactor": 0}
    # Two designs, two refactors and one final response at most.
    for seq in range(1, 6):
        packet = receive(box, handle, seq, deadline)
        for stage, message, fields in packet["events"]:
            if stage not in STEPS or not set(fields) <= EVIDENCE:
                raise ValueError("Unexpected agent event")
            engine.event(task, stage, message, **fields)
        kind = packet["kind"]
        if kind == "error":
            raise RuntimeError(packet["message"])
        if kind == "proposal":
            if frozen is None or not change or "skip" in change:
                raise ValueError("Missing Nosana proposal")
            revised = refactor_edit(src, change)
            if packet["tests"] != frozen or packet["replacement"] != revised:
                raise ValueError(
                    "Worker output differs from the verified model response"
                )
            before, branches = measures(src, engine.runner)
            after, left = measures(revised, engine.runner)
            if (
                after >= before
                or left > branches
                or len(revised.strip()) >= len(src.strip())
                or not revised.strip()
            ):
                raise ValueError("Host rejected production metrics")
            write(engine.output / task.id / test_path, frozen)
            write(
                engine.output / task.id / "change.diff",
                engine.state["tasks"][task.id]["diff"],
            )
            return Proposal(
                raw,
                revised.encode(),
                test_path,
                frozen.encode(),
                False,
                str(change.get("lesson", ""))[:500],
            )
        if kind != "inference":
            raise ValueError("Unexpected worker packet")
        payload = packet["payload"]
        stage = payload["stage"]
        if (
            stage not in counts
            or counts[stage] >= 2
            or payload["path"] != task.path
            or payload["source"] != src
            or (stage == "tests" and frozen is not None)
        ):
            raise ValueError("Unexpected inference request")
        counts[stage] += 1
        if stage == "refactor":
            row = engine.state["tasks"][task.id]
            if frozen is None:
                frozen = test_answer["tests"].strip() + "\n"
            ids = row.get("generated_ids", [])
            if (
                payload["tests"] != frozen
                or row.get("test_code") != frozen
                or row.get("test_path") != test_path
                or len(set(ids)) < 2
                or not set(ids).intersection(row.get("caught_by", []))
                or row.get("tests_sha256")
                != hashlib.sha256(frozen.encode()).hexdigest()
            ):
                raise ValueError("Frozen test evidence could not be verified")
        engine.event(
            task,
            "Testing" if stage == "tests" else "Refactoring",
            f"Nosana · {model.model} · {stage}",
            inference_calls=sum(counts.values()),
            generation_chars=None,
        )
        def progress(chars):
            with engine.lock:
                engine.state["tasks"][task.id]["generation_chars"] = chars
        try:
            if type(model) is ChatModel:
                answer = model.ask(packet["instructions"], on_progress=progress, **payload)
            else:
                answer = model.ask(packet["instructions"], **payload)
        except (json.JSONDecodeError, AttributeError, TypeError, KeyError, IndexError):
            # Invalid structured output goes through the existing bounded repair turn.
            answer = {}
        except (ValueError, OSError) as exc:
            raise ValueError("Nosana inference failed. " + str(exc)) from exc
        if not isinstance(answer, dict):
            answer = {}
        if stage == "tests":
            test_answer = answer
        else:
            change = answer
        box.sandbox.fs.write_bytes(
            box.root + f"/reply-{seq}.json", json.dumps(answer).encode(), atomic=True
        )
    raise RuntimeError("Worker exceeded its inference call limit")
