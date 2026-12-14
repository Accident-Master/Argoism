"""One framed request per mutually authenticated connection. No HTTP API or proxy."""
from hashlib import sha256
from ipaddress import IPv4Address, IPv4Network
import json
from pathlib import Path
import ssl
import struct
import sys

MAX_JOB = 64 << 20
MAX_REPLY = 8 << 20


def private_address(address):
    if not any(IPv4Address(address) in IPv4Network(net)
               for net in ("127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")):
        raise ValueError("Use a loopback or private IPv4 address")
    return address


def encode(obj):
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


def sha(data):
    return sha256(data).hexdigest()


def environment():
    repo = Path(__file__).resolve().parents[1]
    return dict(runner_type="python", python_version=sys.version.split()[0],
                dependency_lock_hash=sha((repo / "uv.lock").read_bytes()))


def runner_hash():
    return sha(b"\0".join(Path(__file__).with_name(name + ".py").read_text("utf8").encode()
                          for name in ("compute_node", "python_profile", "remote_wire")))


def fingerprint(pair, name):
    return sha(ssl.PEM_cert_to_DER_cert((pair / (name + ".crt")).read_text("ascii")))


def context(pair, *, server):
    me, peer = ("hub", "node") if server else ("node", "hub")
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER if server else ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    ctx.verify_mode = ssl.CERT_REQUIRED
    ctx.load_cert_chain(pair / (me + ".crt"), pair / (me + ".key"))
    ctx.load_verify_locations(cafile=str(pair / (peer + ".crt")))
    ctx.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
    return ctx


def check_peer(stream, expected):
    if sha(stream.getpeercert(binary_form=True)) != expected:
        raise ssl.SSLError("Unpaired peer")


def send(stream, raw):
    stream.sendall(struct.pack("!I", len(raw)) + raw)


def receive(stream, limit):
    with stream.makefile("rb") as f:
        prefix = f.read(4)
        if len(prefix) != 4:
            raise ConnectionError("Missing frame")
        n, = struct.unpack("!I", prefix)
        if not 0 < n <= limit:
            raise ValueError("Frame size outside allowed range")
        raw = f.read(n)
        if len(raw) != n:
            raise ConnectionError("Partial frame")
        return json.loads(raw)
