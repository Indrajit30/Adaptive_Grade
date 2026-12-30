"""Local Docker adapter. No shell, network, host mounts, credentials or host execution.

The host compares stdout with the instructor's expected output. The container never
receives expected answers or produces trusted scores. Public multi-tenant execution
requires a separate security review; this adapter is for the local prototype.
"""

import hashlib
import json
import os
import re
import selectors
import shutil
import subprocess
import threading
import time
from uuid import uuid4

VERSION = "python-stdio-docker-v1"
SLOTS = threading.BoundedSemaphore(2)
OUTPUT_LIMIT = 16384
WALL_SECONDS = 8


def client_env():
    return {
        k: v
        for k, v in os.environ.items()
        if k in {"PATH", "HOME", "DOCKER_CONFIG", "DOCKER_CONTEXT"}
    }


def command(args, *, timeout=10):
    return subprocess.run(["docker", *args], capture_output=True, timeout=timeout, env=client_env())


def runner_image(settings):
    if not settings.coding_runner_enabled or not shutil.which("docker"):
        return None
    if not re.fullmatch(r"python@sha256:[a-f0-9]{64}", settings.coding_runner_image):
        return None
    try:
        endpoint = command(
            ["context", "inspect", "--format", "{{.Endpoints.docker.Host}}"], timeout=3
        )
        if endpoint.returncode or not endpoint.stdout.strip().startswith(b"unix://"):
            return None  # Never send source to a remote Docker endpoint.
        system = command(["info", "--format", "{{.OSType}}"], timeout=3)
        if system.returncode or system.stdout.strip() != b"linux":
            return None
        # Some local image stores resolve a manifest ID but not its repository alias.
        # Accept either lookup only when the stored RepoDigests proves the exact pin.
        for candidate in (settings.coding_runner_image, settings.coding_runner_image.split("@")[1]):
            inspected = command(
                ["image", "inspect", "--format", "{{json .}}", candidate], timeout=3
            )
            if inspected.returncode:
                continue
            record = json.loads(inspected.stdout)
            accepted = {
                settings.coding_runner_image,
                "docker.io/library/" + settings.coding_runner_image,
            }
            if accepted.intersection(record.get("RepoDigests") or []) and re.fullmatch(
                r"sha256:[a-f0-9]{64}", record.get("Id", "")
            ):
                return record["Id"]
        return None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def available(settings):
    return runner_image(settings) is not None


def docker_args(name, image, source):
    return [
        "create",
        "--name",
        name,
        "--pull=never",
        "--network=none",
        "--read-only",
        "--user=65534:65534",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--pids-limit=32",
        "--memory=128m",
        "--memory-swap=128m",
        "--cpus=0.5",
        "--ulimit=cpu=2:2",
        "--ulimit=fsize=32768:32768",
        "--ulimit=nofile=64:64",
        "--tmpfs=/tmp:rw,noexec,nosuid,nodev,size=16m",
        "--workdir=/tmp",
        "--log-driver=none",
        "--interactive",
        "--entrypoint=python",
        image,
        "-I",
        "-B",
        "-c",
        source,
    ]


def _capture(process, data):
    """Bound both output streams and wall time while feeding bounded stdin."""
    selector = selectors.DefaultSelector()
    output, errors = bytearray(), bytearray()
    sent = 0
    if data:
        os.set_blocking(process.stdin.fileno(), False)
        selector.register(process.stdin, selectors.EVENT_WRITE, "input")
    else:
        process.stdin.close()
    for stream, destination in ((process.stdout, output), (process.stderr, errors)):
        os.set_blocking(stream.fileno(), False)
        selector.register(stream, selectors.EVENT_READ, destination)
    deadline = time.monotonic() + WALL_SECONDS
    try:
        while selector.get_map():
            if time.monotonic() >= deadline:
                return "timeout", output, errors
            for key, _ in selector.select(0.1):
                if key.data == "input":
                    try:
                        sent += os.write(key.fileobj.fileno(), data[sent : sent + 4096])
                    except BrokenPipeError:
                        sent = len(data)
                    if sent == len(data):
                        selector.unregister(key.fileobj)
                        key.fileobj.close()
                    continue
                chunk = os.read(key.fileobj.fileno(), 4096)
                if not chunk:
                    selector.unregister(key.fileobj)
                else:
                    key.data.extend(chunk)
                    if len(output) + len(errors) > OUTPUT_LIMIT:
                        return "output_limit", output, errors
        try:
            process.wait(timeout=max(0.1, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            return "timeout", output, errors
        return "finished", output, errors
    finally:
        selector.close()


def run_case(source, case, settings):
    if not SLOTS.acquire(timeout=3):
        return {"status": "infrastructure_error"}
    name, process, attempted = "ag-code-" + uuid4().hex, None, False
    try:
        image_id = runner_image(settings)
        if not image_id:
            return {"status": "unavailable"}
        attempted = True
        created = command(docker_args(name, image_id, source), timeout=5)
        if created.returncode:
            return {"status": "infrastructure_error"}
        process = subprocess.Popen(
            ["docker", "start", "--attach", "--interactive", name],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=client_env(),
        )
        state, output, _ = _capture(process, case.stdin.encode("utf-8"))
        if state != "finished":
            return {"status": state}
        inspected = command(["inspect", "--format", "{{json .State}}", name], timeout=3)
        if inspected.returncode:
            return {"status": "infrastructure_error"}
        record = json.loads(inspected.stdout)
        if record.get("Status") != "exited" or record.get("Error"):
            return {"status": "infrastructure_error"}
        exit_code = record.get("ExitCode")
        if record.get("OOMKilled") or exit_code in {137, 152}:
            return {"status": "resource_limit"}
        if exit_code != 0:
            return {"status": "runtime_error"}
        observed = output.decode("utf-8", errors="replace").replace("\r\n", "\n").strip()
        expected = case.expected_stdout.replace("\r\n", "\n").strip()
        return {
            "status": "passed" if observed == expected else "failed",
            "output_sha256": hashlib.sha256(output).hexdigest(),
        }
    except (OSError, subprocess.SubprocessError, BrokenPipeError, ValueError):
        return {"status": "infrastructure_error"}
    finally:
        try:
            if attempted:
                command(["rm", "--force", name], timeout=5)
        except (OSError, subprocess.SubprocessError):
            pass
        if process:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=5)
            for stream in (process.stdin, process.stdout, process.stderr):
                if stream:
                    stream.close()
        SLOTS.release()
