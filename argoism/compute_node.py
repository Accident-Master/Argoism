"""Portable Python 3.12 compute Node. No SQL client, owner credentials or inbound listener."""
import argparse
import base64
import json
import os
from pathlib import Path
import platform
import socket
import subprocess
import sys
import tempfile
import time
import uuid

from argoism import python_profile
from argoism.remote_wire import (MAX_JOB, MAX_REPLY, check_peer, context, encode, environment,
                                 fingerprint, private_address, receive, runner_hash, send, sha)


def verify(job, node):
    spec, files = job["spec"], job["files"]
    inputs = spec["inputs"]
    locked = {"inputs": inputs, "format_locks": spec["format_locks"]} if "format_locks" in spec else inputs
    if (job["spec_hash"] != sha(encode(spec)) or spec["remote"]["node"] != node
            or spec["remote"]["runner"] != runner_hash() or spec["environment_lock"] != environment()
            or spec["code_bundle_hash"] != sha(encode(files))
            or job["input_hash"] != sha(encode(locked)) or not inputs
            or job["run_id"] != str(uuid.uuid5(uuid.NAMESPACE_URL, encode(
                [spec["remote"]["requester"], "run.submit", spec["idempotency_key"]]).decode()))
            or spec["mode"] == "formal" and not job["approval"]):
        raise ValueError("Run lock mismatch")
    source = files[spec["entrypoint_script"]]
    python_profile.validate_script(source)
    data = []
    for item, raw in zip(inputs, job["data"], strict=True):
        value = base64.b64decode(raw, validate=True)
        if sha(value) != item["view_hash"] or item["selector"]["destination"] != "node:" + node:
            raise ValueError("View mismatch")
        data.append(value)
    return source, data


def execute(job, node):
    source, data = verify(job, node)
    with tempfile.TemporaryDirectory(prefix="argoism-job-") as tmp:
        root = Path(tmp).resolve()
        script, output = root / "frozen.py", root / "result.json"
        script.write_bytes(source.encode())
        paths = []
        for i, raw in enumerate(data):
            paths.append(root / f"input-{i}.csv")
            paths[-1].write_bytes(raw)
        args = [sys._base_executable, "-I", "-B", "-S", str(script), str(paths[0]), str(output), *map(str, paths[1:])]
        subprocess.run(args, cwd=root, check=True, timeout=20, stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       env={"SYSTEMROOT": os.environ.get("SYSTEMROOT", ""), "TEMP": tmp, "TMP": tmp,
                            "LD_LIBRARY_PATH": os.environ.get("LD_LIBRARY_PATH", "")})
        if not output.is_file() or output.stat().st_size > 1_000_000:
            raise ValueError("Missing or oversized output")
        return json.loads(output.read_text("utf8"))


def save(path, value):
    tmp = path.with_suffix(".tmp")
    with tmp.open("wb") as f:
        f.write(encode(value))
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


class Node:
    def __init__(self, pair, host, port):
        self.address = (private_address(host), port)
        self.ctx = context(pair, server=False)
        self.hub = fingerprint(pair, "hub")
        self.node = fingerprint(pair, "node")
        self.pending = pair / "pending.json"
        self.runtime = dict(system=platform.system(), release=platform.release()[:64],
                            machine=platform.machine()[:32], environment=environment(), runner=runner_hash())

    def exchange(self, message):
        with socket.create_connection(self.address, timeout=20) as sock:
            with self.ctx.wrap_socket(sock, server_hostname="argoism-hub") as tls:
                check_peer(tls, self.hub)
                send(tls, encode(message))
                reply = receive(tls, MAX_JOB)
        if reply["status"] == "retry":
            raise ConnectionError("Hub unavailable")
        if reply["status"] == "rejected":
            raise ValueError("Hub rejected the request. Check pairing, version, lock and pending state.")
        return reply

    def step(self):
        # A lost claim reply can be requested again. Once execution begins, only
        # its result (or an explicit interruption) may be resent, never the job.
        if self.pending.exists():
            message = json.loads(self.pending.read_bytes())
        else:
            message = dict(action="claim", attempt=str(uuid.uuid4()), runtime=self.runtime)
            save(self.pending, message)
        if message["action"] == "claim":
            reply = self.exchange(message)
            if reply["status"] in ("idle", "closed"):
                self.pending.unlink()
                return False
            job = reply["job"]
            spec = job["spec"]
            message = dict(action="finish", attempt=message["attempt"], run_id=job["run_id"],
                           binding=job["binding"], error="node_interrupted")
            save(self.pending, message)
            print(json.dumps(dict(event="claimed", run_id=job["run_id"], spec_hash=job["spec_hash"],
                                  input_hash=job["input_hash"], code_hash=spec["code_bundle_hash"],
                                  runtime=self.runtime, node=self.node)), flush=True)
            try:
                result = execute(job, self.node)
                message.update(result=result, error=None, result_hash=sha(encode(result)))
                if len(encode(message)) > MAX_REPLY:
                    raise ValueError("Output too large")
            except (ValueError, KeyError, TypeError, OSError, RecursionError, subprocess.SubprocessError) as error:
                message.pop("result", None)
                message.pop("result_hash", None)
                message["error"] = "execution_timeout" if isinstance(error, subprocess.TimeoutExpired) else "execution_failed"
            save(self.pending, message)
        reply = self.exchange(message)
        if reply["status"] != "closed" or reply["run_id"] != message["run_id"]:
            raise ValueError("Invalid acknowledgement")
        print(json.dumps(dict(event="acknowledged", **reply)), flush=True)
        self.pending.unlink()
        return True

    def run(self, once=False):
        with self.pending.with_suffix(".lock").open("a+b") as guard:
            guard.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(guard.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
            delay = 1
            while True:
                try:
                    done = self.step()
                    if once:
                        return
                    delay = 1
                    if not done:
                        time.sleep(2)
                except OSError:
                    print("Connection or local I/O interrupted. Retaining pending delivery.", file=sys.stderr, flush=True)
                    time.sleep(delay)
                    delay = min(delay * 2, 30)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pair", type=Path, required=True)
    parser.add_argument("--host", required=True)
    parser.add_argument("--port", type=int, default=8778)
    parser.add_argument("--once", action="store_true")
    opts = parser.parse_args()
    Node(opts.pair, opts.host, opts.port).run(opts.once)
