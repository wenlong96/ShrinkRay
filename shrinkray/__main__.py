"""CLI and localhost dashboard entry point."""

from __future__ import annotations

import argparse
import shlex
import os
from pathlib import Path
import sys

from .repo import example, load
from .engine import Engine
from .runtime import LocalRuntime
from .model import ChatModel, ExchangeModel
from .agent import AgentEngine
from .suites import choose
from . import cloud, nosana


def main():
    p = argparse.ArgumentParser(description="ShrinkRay | Test-first code reduction")
    p.add_argument(
        "command",
        nargs="?",
        choices=["serve", "run", "demo", "check", "doctor", "nosana-models"],
        default="serve",
    )
    p.add_argument(
        "repository",
        nargs="?",
        help="Trusted local Git repository. Defaults to the bundled example.",
    )
    p.add_argument(
        "--example",
        choices=["parcel", "posy"],
        help="Bundled example to analyze without launching its app",
    )
    p.add_argument("--ref", default="HEAD", help="Commit or ref to use as baseline")
    p.add_argument(
        "--changed-only",
        action="store_true",
        help="Limit edits to files touched by ref vs its first parent",
    )
    p.add_argument(
        "--exchange", type=Path, help="External LLM via request/response JSON files"
    )
    p.add_argument(
        "--project-test",
        help="Existing Node project test command, e.g. npm test. Model mode only.",
    )
    p.add_argument(
        "--copy-node-modules",
        action="store_true",
        help="Copy installed root node_modules into each temporary workspace",
    )
    p.add_argument(
        "--daytona", action="store_true", help="Execute in fresh Daytona sandboxes"
    )
    p.add_argument("--daytona-image", help="Registered Linux image name or ID")
    p.add_argument(
        "--qwen", action="store_true", help="Use QwenCloud Singapore pay-as-you-go"
    )
    p.add_argument(
        "--nosana",
        action="store_true",
        help="Qwen Cloud plans, Daytona agents use Nosana inference",
    )
    p.add_argument(
        "--nosana-model",
        action="append",
        metavar="ID",
        help="Worker model ID. Repeat for round-robin assignment. Without a terminal, default to the first available model.",
    )
    p.add_argument(
        "--nosana-endpoint",
        metavar="URL",
        help="Optional dedicated Nosana deployment chat-completions URL",
    )
    p.add_argument(
        "--alook",
        action="store_true",
        help="Enable local Alook bot review bridge while serving",
    )
    p.add_argument("--cloud", action="store_true", help="Use Qwen and Daytona together")
    p.add_argument(
        "--verify",
        action="store_true",
        help="Verify the model before opening the dashboard. The run checks Daytona using its integration sandbox.",
    )
    p.add_argument(
        "--workers",
        default="auto",
        choices=["auto"] + [str(i) for i in range(1, 9)],
        help="Planner-selected concurrency by default, or fixed slots",
    )
    p.add_argument(
        "--max-sandboxes",
        type=int,
        help="Total task sandbox creations per run, excluding one integration sandbox (Daytona default 3)",
    )
    p.add_argument(
        "--max-workers", dest="max_sandboxes", type=int, help=argparse.SUPPRESS
    )
    p.add_argument("--limit", type=int, default=12)
    p.add_argument(
        "--timeout", type=int, default=30, help="Seconds per test/probe process"
    )
    p.add_argument(
        "--runner", choices=["auto", "unittest", "pytest", "go", "node"], default="auto"
    )
    p.add_argument(
        "--model",
        action="store_true",
        help="Opt in to sending code and test feedback to SHRINKRAY_CHAT_URL",
    )
    p.add_argument(
        "--home",
        type=Path,
        default=Path(os.getenv("SHRINKRAY_HOME", "~/.shrinkray")),
    )
    p.add_argument("--branch", help="Create a new local review branch on run only")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--open", action="store_true", help="Open dashboard in browser")
    args = p.parse_args()
    if args.command == "nosana-models":
        if args.repository or args.example:
            p.error("nosana-models takes no repository")
        try:
            nosana.show(nosana.catalog(cloud.credential("NOSANA_API_KEY")))
            return 0
        except (ValueError, OSError) as exc:
            p.error(str(exc))
    if args.alook and args.command != "serve":
        p.error("--alook requires serve")
    if (args.nosana_model or args.nosana_endpoint) and not args.nosana:
        p.error("Use --nosana to select Nosana workers")
    if args.nosana:
        args.cloud = True
    if args.example and (
        args.repository
        or args.changed_only
        or args.ref != "HEAD"
        or args.branch
        or args.command == "doctor"
    ):
        p.error("Use --example without a repository, Git options or doctor")
    if args.verify and (args.command != "serve" or not args.cloud):
        p.error("--verify requires serve --cloud")
    args.qwen = args.qwen or args.cloud
    args.daytona = args.daytona or args.cloud
    if args.command == "doctor" and (
        args.repository
        or args.exchange
        or not (args.qwen or args.model or args.daytona)
    ):
        p.error(
            "Use doctor --cloud, doctor --daytona, doctor --qwen or doctor --model without a repository"
        )
    if args.qwen and (args.model or args.exchange):
        p.error("Choose --qwen, --model or --exchange")
    if args.daytona_image and not args.daytona:
        p.error("--daytona-image requires --daytona or --cloud")
    if args.daytona and args.copy_node_modules:
        p.error(
            "Use a Daytona image with Linux dependencies instead of --copy-node-modules"
        )
    if args.command == "check" and args.qwen:
        p.error("Use check REPO --daytona for repository preflight without inference")
    if args.command in ("run", "check") and not (args.repository or args.example):
        p.error("Pass a local repository or use the demo command")
    if args.command == "demo" and args.repository:
        p.error("Use run for a repository")
    if args.branch and args.command != "run":
        p.error("--branch requires run")
    if args.workers != "auto":
        args.workers = int(args.workers)
    if "--max-workers" in sys.argv or any(
        x.startswith("--max-workers=") for x in sys.argv
    ):
        print(
            "Deprecated --max-workers now means --max-sandboxes (total per run). Use --workers for concurrency.",
            file=sys.stderr,
        )
    if args.max_sandboxes is None and args.daytona:
        args.max_sandboxes = 3
    if args.max_sandboxes is not None and args.max_sandboxes < 1:
        p.error("--max-sandboxes must be a positive integer")
    if args.timeout <= 0 or not 1 <= args.limit <= 100:
        p.error("Use 1–8 workers, 1–100 tasks and a positive timeout")
    try:
        source = (
            load(args.repository, args.ref, args.changed_only)
            if args.repository
            else example(args.example or "parcel")
        )
        if args.daytona or args.qwen:
            cloud.ensure_shareable(source.files)
        args.runner = choose(source, args.runner)
        if args.command == "check" and (args.exchange or args.model):
            p.error("check runs without --model or --exchange")
        if args.exchange and args.model:
            p.error("Choose either --exchange or --model")
        model = (
            cloud.qwen()
            if args.qwen
            else (
                ExchangeModel(args.exchange)
                if args.exchange
                else ChatModel() if args.model else None
            )
        )
        worker_models = (
            nosana.configured(args.nosana_model, args.nosana_endpoint)
            if args.nosana
            else []
        )
        args.worker_labels = [client.model for client in worker_models]
        if worker_models:
            print("Planner · Qwen Cloud ·", model.model)
            print("Daytona workers · Nosana ·", ", ".join(args.worker_labels))
        command = shlex.split(args.project_test) if args.project_test else None
        if command and (
            (not model and args.command != "check") or args.runner != "node"
        ):
            p.error("--project-test requires --runner node and --model or --exchange")
        modules = None
        if args.copy_node_modules:
            if not source.repo or not (source.repo / "node_modules").is_dir():
                p.error(
                    "--copy-node-modules requires an installed root node_modules folder"
                )
            modules = source.repo / "node_modules"
        key = cloud.credential("DAYTONA_API_KEY") if args.daytona else None

        def runtime():
            if args.daytona:
                return cloud.DaytonaRuntime(key, args.timeout, args.daytona_image)
            return LocalRuntime(args.timeout, modules)

        if args.verify or args.command == "doctor":
            for client in worker_models:
                if cloud.doctor(client, None):
                    return 1
        if args.command == "doctor":
            return cloud.doctor(model, runtime() if args.daytona else None)
        if args.verify and cloud.doctor(model, None):
            return 1
        args.model_label = getattr(model, "model", None)
        print("Execution:", "Daytona " + cloud.daytona_api() if args.daytona else "Local", flush=True)
        if args.command == "check":
            from .preflight import check

            return check(source, args.runner, runtime(), command)
        impl = AgentEngine if model or args.runner in ("node", "go") else Engine
        print(
            "Runner", args.runner, "·", "LLM tests" if model else "offline", flush=True
        )

        def create():
            return impl(
                source,
                args.home.expanduser().resolve(),
                args.workers,
                args.limit,
                runtime(),
                model,
                args.runner,
                args.branch,
                max_sandboxes=args.max_sandboxes,
                **({"project_test": command} if command else {}),
                **({"worker_models": worker_models} if worker_models else {}),
            )

        if args.command == "serve":
            from .server import serve

            serve(create, source, args)
            return 0
        engine = create()
        state = engine.run()
        print(f"Workers {state['workers']} · {state['worker_mode']}")
        if state["max_sandboxes"] is not None:
            print(
                "Task sessions requested",
                state["sandbox_requests"],
                "of",
                state["max_sandboxes"],
                "· Deferred",
                state["deferred"],
            )
        for t in state["tasks"].values():
            print(
                f"{t['id']}  {t['stage']:9} {t['path']} → {t['name']}  {t['message']}"
            )
        print(
            f"{state['status']} · {state['accepted']} merged · {state['removed']} production lines removed · {state['passed']} tests"
        )
        print("Run directory", engine.output)
        if state.get("branch"):
            print("Review branch", state["branch"], state["commit"])
        if state.get("error"):
            print(state["error"], file=sys.stderr)
            return 1
        return 0
    except (ValueError, OSError, KeyError, RuntimeError) as e:
        p.error(str(e))


if __name__ == "__main__":
    sys.exit(main())
