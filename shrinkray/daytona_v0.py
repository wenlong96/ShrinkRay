"""Daytona SDK 2.x v0 equivalents for the operations used by DaytonaBox and relay."""

import math
import shlex
import uuid
from contextlib import contextmanager
from types import SimpleNamespace


@contextmanager
def _operation(label):
    # SDK responses can include sensitive request details. Never relay them to the UI.
    try:
        yield
    except Exception as exc:
        raise RuntimeError(f"Daytona v0 {label} failed ({type(exc).__name__})") from None


def create(client, image, lifetime):
    from daytona.v0 import CreateSandboxFromSnapshotParams

    with _operation("sandbox creation"):
        params = CreateSandboxFromSnapshotParams(
            language="python", snapshot=image, labels={"app": "shrinkray"},
            public=False, network_block_all=True, ephemeral=True,
            ttl_minutes=math.ceil(lifetime / 60),
        )
        return Sandbox(client.v0.create(params, timeout=60))


class Sandbox:
    def __init__(self, raw):
        self.raw = raw
        self.id = raw.id
        self.state = raw.state
        self.fs = Files(raw.fs)
        self.process = Processes(raw.process)

    def wait(self, *, until, timeout):
        with _operation("startup"):
            self.raw.wait_for_sandbox_start(timeout=timeout)

    def delete(self, *, timeout):
        with _operation("sandbox deletion"):
            self.raw.delete(timeout=timeout, wait=True)


class Files:
    def __init__(self, fs):
        self.fs = fs

    def mkdir(self, path):
        with _operation("directory creation"):
            self.fs.create_folder(path, "700", request_timeout=30)

    def write_bytes(self, path, data, *, atomic=False):
        # The guest polls reply files. Publish each complete response by rename.
        target = path + "." + uuid.uuid4().hex if atomic else path
        with _operation("upload"):
            self.fs.upload_file(data, target, timeout=60)
            if atomic:
                self.fs.move_files(target, path, request_timeout=30)

    def read_bytes(self, path, *, max_response_bytes):
        data = bytearray()
        with _operation("worker packet download"):
            for part in self.fs.download_file_stream(path, timeout=30):
                if len(data) + len(part) > max_response_bytes:
                    raise ValueError("Oversized worker packet")
                data.extend(part)
        return bytes(data)


class Processes:
    def __init__(self, process):
        self.process = process

    def run(self, *, argv, cwd, env, execution_timeout, timeout):
        # v0 executes a shell string. Quote every argument and combine test streams.
        with _operation("process execution"):
            result = self.process.exec(
                shlex.join(argv) + " 2>&1", cwd=cwd, env=env, timeout=execution_timeout
            )
        output = result.result or ""
        return SimpleNamespace(
            output=output, stdout=output, stderr="", exit_code=result.exit_code,
            reason="timed_out" if result.exit_code == 124 else "exited",
        )

    def start(self, *, argv, cwd, execution_timeout):
        from daytona.v0 import SessionExecuteRequest

        session = "sr-" + uuid.uuid4().hex
        # The request timeout bounds launch only. GNU timeout bounds the guest.
        command = "cd " + shlex.quote(cwd) + " && " + shlex.join(
            ["timeout", "-k", "5", str(execution_timeout), *argv]
        )
        with _operation("worker launch"):
            self.process.create_session(session, request_timeout=30)
            request = SessionExecuteRequest(command=command, run_async=True)
            launch = self.process.execute_session_command(session, request, timeout=30)

        def get():
            with _operation("worker status"):
                status = self.process.get_session_command(session, launch.cmd_id, request_timeout=30)
            # The relay checks only for a non-None exit marker, including exit code 0.
            return SimpleNamespace(exited_at=status.exit_code)

        return SimpleNamespace(id=launch.cmd_id, get=get)
