"""Runs only inside the isolated guest. Exercise a lost acknowledgement and a real process exit."""
import json
from pathlib import Path
import socket
import subprocess
import sys
import time
from uuid import uuid4

from argoism.compute_node import Node
from argoism.remote_wire import check_peer, encode, send, sha

pair = Path("pair")
host, port = "10.0.2.2", int(sys.argv[1])
once = [sys.executable, "-m", "argoism.compute_node", "--pair", str(pair), "--host", host,
        "--port", str(port), "--once"]


class LoseAcknowledgement(Node):
    def exchange(self, message):
        if message["action"] != "finish":
            reply = super().exchange(message)
            if reply["status"] == "claimed":
                assert super().exchange(message) == reply
                print("IDENTICAL_CLAIM")
            return reply
        with socket.create_connection(self.address, timeout=20) as sock:
            with self.ctx.wrap_socket(sock, server_hostname="argoism-hub") as tls:
                check_peer(tls, self.hub)
                send(tls, encode(message))
                # Drop this connection without reading the reply. The durable
                # outbox must be sufficient after a new Node process starts.
        raise ConnectionError("ack lost")


if __name__ == "__main__":
    print("GUEST_BOOT", sha(Path("/proc/sys/kernel/random/boot_id").read_bytes()))
    node = LoseAcknowledgement(pair, host, port)
    for reason in ("revoked", "expired"):
        assert not node.step(), reason
    try:
        node.step()
        raise AssertionError("expected lost acknowledgement")
    except ConnectionError as e:
        assert str(e) == "ack lost"
    saved = json.loads(node.pending.read_bytes())
    assert saved["result"] == {"count": 3, "sum": 410}
    print("LOST_ACK", saved["run_id"], flush=True)
    time.sleep(5)
    subprocess.run(once, check=True, timeout=60)
    assert not node.pending.exists()
    normal = Node(pair, host, port)
    assert normal.exchange(saved)["state"] == "succeeded"
    print("IDENTICAL_RESULT", saved["result_hash"])
    try:
        normal.exchange(dict(saved, result={"changed": True}))
        raise AssertionError("Changed delivery accepted")
    except ValueError:
        print("CHANGED_RESULT_REFUSED")
    # Interrupt the next real worker after its claim and before a result can be persisted.
    with subprocess.Popen(once, stdout=subprocess.PIPE, text=True) as worker:
        event = json.loads(worker.stdout.readline())
        assert event["event"] == "claimed"
        worker.kill()
        worker.wait()
        print("INTERRUPTED", event["run_id"])
    subprocess.run(once, check=True, timeout=60)
    assert normal.exchange(dict(action="claim", attempt=str(uuid4()), runtime=normal.runtime))["status"] == "idle"
    print("GUEST_DONE")
