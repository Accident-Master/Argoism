"""B6-12 requires an independent QEMU guest. Never fall back to a second host process."""
import json
from pathlib import Path
import platform
import socket
import subprocess
import sys
import time

import pytest

from argoism.core import Ledger, digest, now
from argoism.postgres import configure
from argoism.remote_wire import fingerprint, private_address
from conftest import Client, start
from node_vm import assemble, boot, home
from support import call, dataset, ok
from test_stata import confirm_run
from test_team import session


def test_remote_node(tmp_path):
    assert (home / "kernel").exists(), "Set ARGOISM_TEST_GUEST to the isolated QEMU runtime directory"
    assert platform.system() == "Windows"
    with pytest.raises(ValueError):
        private_address("0.0.0.0")
    evidence = tmp_path / "b6-evidence"
    evidence.mkdir()
    root, pair = tmp_path / "hub", tmp_path / "pair"
    configure(root)
    destination = subprocess.check_output([sys.executable, "-m", "argoism", "pair-node", pair], text=True).strip()
    assert destination == "node:" + fingerprint(pair / "node", "node")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    files = {f"work/pair/{p.name}": p.read_bytes() for p in (pair / "node").iterdir()}
    assert set(files) == {"work/pair/node.key", "work/pair/hub.crt", "work/pair/node.crt"}
    for name in ("uv.lock", "argoism/__init__.py", "argoism/python_profile.py",
                 "argoism/compute_node.py", "argoism/remote_wire.py"):
        files["work/" + name] = Path(name).read_bytes()
    files["work/guest_case.py"] = Path(__file__).with_name("guest_case.py").read_bytes()
    image = tmp_path / "guest.img"
    assemble(image, f"python3.12 -u guest_case.py {port}", files)
    cmd = [sys.executable, "-m", "argoism", "serve", "--instance", root, "--port", "0",
           "--node-pair", pair / "hub", "--node-port", str(port)]
    with start(root, tmp_path / "server.log", command=cmd) as c:
        c.init()
        ledger = Ledger(root)
        data = dataset(c)
        s = session(c, data, "FR18")
        sid, snap = s["session_id"], data["snapshot_id"]

        def example(token, *args):
            return json.loads(subprocess.check_output(
                [sys.executable, "tools/remote_example.py", "--port", c.base.split(":")[2].split("/")[0], *args],
                input=token + "\n", text=True, timeout=40))

        def schedule(name, *, expiry=None, approve=True):
            member = call(c, "/team", dict(action="invite", name=name, role="researcher"))
            if expiry:
                task = call(c, "/team", dict(action="assign", title=name, member=member["member"], session=sid,
                    expires_at=expiry, shares=[dict(snapshot_id=snap, capability="compute", selector=dict(
                        purpose="FR18", destination=destination, columns=["city_id", "year", "gdp"]))]))
            else:
                task = example(c.token, "assign", member["member"], snap, sid, destination)
            auth = call(c, "/team", dict(action="agent", task=task["task"]), token=member["token"])
            run = example(auth["token"], "submit", sid)
            assert run["state"] == "awaiting_owner_confirmation"
            assert run["remote"]["task"] == task["task"] and run["remote"]["requester"] == auth["principal_id"]
            assert confirm_run(c, run, token=auth["token"]).status_code == 403
            if approve:
                assert ok(confirm_run(c, run))["state"] == "ready"
            return run

        revoked = schedule("revoked")
        call(c, "/team", dict(action="cancel", target=revoked["remote"]["task"]))
        expires = now(12)
        expired = schedule("expired", expiry=expires)
        formal = schedule("formal")
        interrupted = schedule("interrupted")
        pending = schedule("pending", approve=False)
        rid = formal["run_id"]
        # All submission CLIs exited. Close the Owner browser-equivalent HTTP session too.
        c.http.close()
        while now() <= expires:
            time.sleep(.1)
        with ledger.connection() as sql:
            assert sql.execute("SELECT count(*) FROM runs WHERE state='ready'").fetchone()[0] == 4
        serial = evidence / "remote-guest.log"
        before_retry = False
        with serial.open("wb") as log, subprocess.Popen(boot(image), stdin=subprocess.DEVNULL,
                                                       stdout=log, stderr=log) as vm:
            try:
                limit = time.monotonic() + 180
                while vm.poll() is None:
                    assert time.monotonic() < limit, "Guest timed out"
                    text = serial.read_text("utf8", errors="replace")
                    if not before_retry and "LOST_ACK" in text and "acknowledged" not in text:
                        with ledger.connection() as sql:
                            before_retry = bool(sql.execute("SELECT 1 FROM acceptance_receipts WHERE run_id=?",
                                                            (rid,)).fetchone())
                    time.sleep(.15)
            finally:
                if vm.poll() is None:
                    vm.kill()
                    vm.wait()
        image.unlink()
        text = serial.read_text("utf8", errors="replace")
        assert vm.returncode == 0 and "FR18_EXIT_0" in text, text[-1100:]
        for mark in ("Linux ", "GUEST_BOOT", "IDENTICAL_CLAIM", "LOST_ACK " + rid, "IDENTICAL_RESULT",
                     "CHANGED_RESULT_REFUSED", "INTERRUPTED " + interrupted["run_id"], "GUEST_DONE"):
            assert mark in text, mark
        assert before_retry
        reopened = Client(c.base, root, c.process)
        result = example(reopened.token, "read", rid)
        assert result["state"] == "succeeded" and result["result"] == {"count": 3, "sum": 410}
        assert result["synthetic"] and result["human_decision"] == "pending"
        assert result["remote_runtime"]["system"] == "Linux"
        assert result["remote_runtime"]["environment"] == formal["environment_lock"]
        assert result["remote_runtime"]["runner"] == formal["remote"]["runner"]
        assert result["input_locks"][0]["snapshot_id"] == snap
        assert result["artifact_sha256"] == digest(result["result"])
        event = next(json.loads(line) for line in text.splitlines() if line.startswith('{"event": "claimed"'))
        assert event["run_id"] == rid and event["node"] == destination[5:]
        for key in ("input_manifest_hash", "code_hash", "env_hash", "remote", "input_locks", "checkpoint_id"):
            assert formal[key] == result[key]
        assert event["code_hash"] == result["code_hash"] and event["input_hash"] == result["input_manifest_hash"]
        with ledger.connection() as sql:
            assert sql.execute("SELECT count(*) FROM acceptance_receipts").fetchone()[0] == 1
            assert sql.execute("SELECT count(*) FROM run_artifacts").fetchone()[0] == 1
            records = {r["id"]: dict(r) for r in sql.execute(
                "SELECT id,state,terminal_reason,spec_hash,approval_ref FROM runs")}
            assert records[rid]["approval_ref"] and records[rid]["spec_hash"] == event["spec_hash"]
            assert result["receipt_hash"] == digest(dict(run_id=rid, spec_hash=event["spec_hash"],
                                                   result_sha256=result["artifact_sha256"], synthetic=True))
            for run in (revoked, expired):
                record = records[run["run_id"]]
                assert record["state"] == "blocked" and record["terminal_reason"] == "access_denied"
                assert not sql.execute("SELECT 1 FROM operation_journal WHERE operation_type='node.claim' AND idempotency_key=?",
                                       (run["run_id"],)).fetchone()
            assert records[interrupted["run_id"]]["terminal_reason"] == "node_interrupted"
            assert records[pending["run_id"]]["state"] == "awaiting_owner_confirmation"
        proof = dict(host=platform.system(), release=platform.release(), snapshot=snap, run=result, jobs=records,
                     receipt_before_redelivery=before_retry, receipts=1, artifacts=1,
                     revoked=revoked["run_id"], expired=expired["run_id"], interrupted=interrupted["run_id"])
        (evidence / "remote.json").write_text(json.dumps(proof, indent=2), "utf8")
        print("B6-12 Windows -> QEMU Linux", rid, result["receipt_hash"], "receipt count 1")
