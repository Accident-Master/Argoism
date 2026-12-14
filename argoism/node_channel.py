"""Separate mTLS port for one pinned Node. The user's HTTP service stays on loopback."""
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
import socketserver
import threading

from argoism.core import Problem
from argoism.remote_wire import (MAX_REPLY, check_peer, context, encode, fingerprint,
                                 private_address, receive, send)


def pair_node(destination):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    destination.mkdir(mode=0o700, parents=True, exist_ok=False)
    for name in ("hub", "node"):
        (destination / name).mkdir(mode=0o700)
    for name, purpose in (("hub", ExtendedKeyUsageOID.SERVER_AUTH), ("node", ExtendedKeyUsageOID.CLIENT_AUTH)):
        key = ec.generate_private_key(ec.SECP256R1())
        subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "argoism-" + name)])
        at = datetime.now(UTC)
        cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject).public_key(key.public_key())
                .serial_number(x509.random_serial_number()).not_valid_before(at - timedelta(minutes=5))
                .not_valid_after(at + timedelta(days=365))
                .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
                .add_extension(x509.SubjectAlternativeName([x509.DNSName("argoism-" + name)]), critical=False)
                .add_extension(x509.ExtendedKeyUsage([purpose]), critical=True)
                .sign(key, hashes.SHA256()))
        for folder in ("hub", "node"):
            (destination / folder / (name + ".crt")).write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        private = destination / name / (name + ".key")
        private.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                              serialization.NoEncryption()))
        private.chmod(0o600)
    return "node:" + fingerprint(destination / "hub", "node")


@contextmanager
def gateway(ledger, pair, address, port):
    if pair is None:
        if address != "127.0.0.1" or port != 8778:
            raise ValueError("Node options require --node-pair")
        yield
        return
    if not ledger.team or not (ledger.root / "team.ready").is_file():
        raise ValueError("A paired Node requires an initialized PostgreSQL team")
    from argoism.postgres import connection_errors
    from argoism.remote_hub import dispatch
    unavailable = connection_errors()
    ctx = context(pair, server=True)
    peer = fingerprint(pair, "node")

    class Handler(socketserver.BaseRequestHandler):
        def handle(self):
            self.request.settimeout(15)
            try:
                private_address(self.client_address[0])
                with ctx.wrap_socket(self.request, server_side=True) as stream:
                    check_peer(stream, peer)
                    try:
                        reply = dispatch(ledger, receive(stream, MAX_REPLY))
                    except unavailable:
                        reply = dict(status="retry")
                    except (Problem, ValueError, TypeError, RecursionError):
                        reply = dict(status="rejected")
                    send(stream, encode(reply))
            except (ValueError, OSError):
                return  # An interrupted response can be retried with the original attempt.

    with socketserver.TCPServer((private_address(address), port), Handler) as server:
        ledger.remote_node = peer
        thread = threading.Thread(target=server.serve_forever, args=(0.1,), name="argoism-node-gateway")
        thread.start()
        try:
            yield
        finally:
            server.shutdown()
            thread.join()
            ledger.remote_node = None
