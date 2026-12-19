"""Local Alook bot handoff. No outbound chat calls, keys, diffs, test text or raw logs."""

import hashlib
import json
from pathlib import PurePosixPath

from .engine import write


def summary(engine):
    state = engine.view()
    tasks = []
    for row in state["tasks"].values():
        tasks.append(
            dict(
                id=row["id"],
                file=PurePosixPath(row["path"]).name,
                stage=row["stage"],
                worker=row.get("worker"),
                model=row.get("worker_model", state.get("model_id")),
                removed=row.get("reduction", 0) if row["stage"] == "Merged" else 0,
                new_tests=row.get("cases", 0),
                mutation_caught=bool(row.get("caught_by")),
                attempts=len(row.get("attempts", [])),
                inference_calls=row.get("inference_calls"),
            )
        )
    status = {
        name: state.get(name)
        for name in (
            "id",
            "status",
            "runtime",
            "model_id",
            "worker_provider",
            "worker_models",
            "workers",
            "sandbox_requests",
            "max_sandboxes",
            "passed",
            "added",
            "removed",
            "accepted",
            "deferred",
            "review",
        )
    }
    status["tasks"] = tasks
    patch = engine.output / "production.patch"
    if state["status"] == "Complete" and state["accepted"] and patch.exists():
        status["sha256"] = hashlib.sha256(patch.read_bytes()).hexdigest()
    return status


def record(engine, data):
    current = summary(engine)
    if (
        not isinstance(data, dict)
        or not current.get("sha256")
        or current["id"] != data.get("id")
        or current["sha256"] != data.get("sha256")
    ):
        raise ValueError("Select the latest completed run and its exact patch hash.")
    decision = data.get("decision")
    note = data.get("note", "")
    if (
        decision not in ("reviewed", "changes")
        or not isinstance(note, str)
        or len(note) > 400
    ):
        raise ValueError("Expected reviewed or changes and up to 400 characters.")
    review = dict(
        id=current["id"], sha256=current["sha256"], decision=decision, note=note.strip()
    )
    write(engine.output / "review.json", json.dumps(review, indent=2))
    engine.update(review=review)
    return review
