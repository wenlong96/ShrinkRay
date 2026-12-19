"""Entrypoint packaged into each network-isolated Daytona task machine."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import tarfile
import time

from .agent import AgentEngine
from .engine import write
from .planner import Task
from .repo import Source
from .runtime import LocalRuntime


class Bridge:
    """The coordinator exchanges only JSON via the Daytona filesystem API."""

    def __init__(self):
        self.sequence = 0
        self.events = []

    def send(self, kind, **fields):
        self.sequence += 1
        write(
            Path("out.json"),
            json.dumps(
                dict(seq=self.sequence, kind=kind, events=self.events, **fields)
            ),
        )
        self.events = []

    def ask(self, instructions, **payload):
        self.send("inference", instructions=instructions, payload=payload)
        incoming = Path(f"reply-{self.sequence}.json")
        deadline = time.monotonic() + 240
        while not incoming.is_file():
            if time.monotonic() > deadline:
                raise TimeoutError("Inference relay timed out")
            time.sleep(0.15)
        return json.loads(incoming.read_text(encoding="utf-8"))


def main():
    bridge = Bridge()
    try:
        cfg = json.loads(Path("agent.json").read_text(encoding="utf-8"))
        task = Task(**cfg["task"])
        archive = Path.cwd().with_suffix(".tar.gz")
        if hashlib.sha256(archive.read_bytes()).hexdigest() != cfg["digest"]:
            raise ValueError("Repository bundle changed")
        with tarfile.open(archive, "r:gz") as tar:
            files = {
                member.name: tar.extractfile(member).read()
                for member in tar
                if member.isfile()
            }
        engine = AgentEngine(
            Source("task", "snapshot", files),
            Path("agent-home"),
            model=bridge,
            runtime=LocalRuntime(cfg["timeout"]),
            runner=cfg["runner"],
            project_test=cfg["project_test"],
        )
        engine.original_suite = cfg["baseline"]
        engine.skills.get = lambda rule: cfg["skill"]

        def event(task, stage, message, **fields):
            bridge.events.append([stage, message, fields])

        engine.event = event
        proposal = engine.worker(task, files)
        bridge.send(
            "proposal",
            tests=proposal.tests.decode(),
            replacement=proposal.replacement.decode(),
        )
    except Exception as exc:
        bridge.send("error", message=str(exc)[:1800])
