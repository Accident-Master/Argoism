from abc import ABC, abstractmethod
from dataclasses import dataclass
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

import yaml

from argoism.core import Problem, sha, now


def atomic_write(path, data, *, replace=True):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        temporary = Path(out.name)
        out.write(data)
        out.flush()
        os.fsync(out.fileno())
    try:
        if replace:
            os.replace(temporary, path)
        else:
            try:
                os.link(temporary, path)
            except FileExistsError:
                pass
    finally:
        temporary.unlink(missing_ok=True)


def corrupt():
    return Problem(409, "STORAGE_INTEGRITY", "An object failed integrity verification")


@dataclass(frozen=True)
class ObjectRef:
    sha256: str
    size_bytes: int


class StorageBackend(ABC):
    @abstractmethod
    def stage(self, token: str, body: bytes) -> str: ...

    @abstractmethod
    def seal(self, body: bytes) -> ObjectRef: ...

    @abstractmethod
    def verify(self, reference: ObjectRef) -> Path: ...

    @abstractmethod
    def materialize_readonly(self, reference: ObjectRef) -> bytes: ...

    def pin(self, sql, snapshot_id, name, object_id, role="authority"):
        sql.execute("INSERT INTO snapshot_files VALUES (?,?,?,?,?)",
                    (snapshot_id, name, role, object_id, now()))

    def inventory(self, sql):
        return [dict(row) for row in sql.execute("SELECT * FROM storage_objects ORDER BY id")]

    def unpin(self, *args):
        raise Problem(409, "FEATURE_DISABLED_IN_PHASE", "Published references are immutable")

    def purge_approved(self, *args):
        raise Problem(409, "FEATURE_DISABLED_IN_PHASE", "Object deletion is disabled")


class DvcBackend(StorageBackend):
    def __init__(self, root, security_domain, retention_domain):
        self.root = root
        self.domain = root / "storage" / security_domain / retention_domain
        self.work = self.domain / "worktree"
        self.remote = self.domain / "remote"

    def command(self, *args):
        env = {**os.environ, "DVC_NO_ANALYTICS": "true", "DVC_NO_UPDATE": "true",
               "DVC_SYSTEM_CONFIG_DIR": str(self.domain / "system-config"),
               "DVC_GLOBAL_CONFIG_DIR": str(self.domain / "global-config")}
        try:
            result = subprocess.run([sys.executable, "-m", "dvc", *args], cwd=self.work, env=env,
                                    capture_output=True, timeout=45, check=False)
        except (OSError, subprocess.TimeoutExpired):
            raise Problem(503, "STORAGE_UNAVAILABLE", "DVC is unavailable", retryable=True) from None
        if result.returncode:
            raise Problem(503, "STORAGE_UNAVAILABLE", "DVC operation failed", retryable=True)

    def setup(self):
        self.work.mkdir(parents=True, exist_ok=True)
        config = self.work / ".dvc/config"
        if not config.exists():
            self.command("init", "--no-scm")
        marker = self.domain / "configured"
        if not marker.exists():
            self.command("cache", "dir", ".dvc/cache")
            self.command("config", "cache.type", "copy")
            self.command("config", "core.site_cache_dir", "../site-cache")
            self.command("remote", "add", "-d", "-f", "objects", "../remote")
            atomic_write(marker, b"DVC 3.67.1\n")

    def stage(self, token, body):
        relative = f"staging/{token}.bin"
        atomic_write(self.root / relative, body)
        return relative

    def pointer(self, digest):
        if not re.fullmatch(r"[a-f0-9]{64}", digest):
            raise corrupt()
        return self.work / "objects" / f"{digest}.dvc"

    def remote_blob(self, digest):
        pointer = self.pointer(digest)
        try:
            data = yaml.safe_load(pointer.read_bytes())
            [entry] = data["outs"]
            md5 = entry["md5"]
            if entry["path"] != digest or not re.fullmatch(r"[a-f0-9]{32}", md5):
                raise ValueError
        except (OSError, ValueError, KeyError, TypeError, yaml.YAMLError):
            raise corrupt() from None
        return self.remote / "files" / "md5" / md5[:2] / md5[2:]

    def verify(self, reference):
        blob = self.remote_blob(reference.sha256)
        try:
            if not blob.is_file() or blob.stat().st_size != reference.size_bytes:
                raise corrupt()
            if sha(blob.read_bytes()) != reference.sha256:
                raise corrupt()
        except OSError:
            raise corrupt() from None
        return blob

    def materialize_readonly(self, reference):
        # DVC's local remote houses immutable object bytes. A byte copy leaves
        # both the DVC cache and remote isolated from the caller.
        data = self.verify(reference).read_bytes()
        if sha(data) != reference.sha256:
            raise corrupt()
        return data

    def seal(self, body):
        reference = ObjectRef(sha(body), len(body))
        self.setup()
        pointer = self.pointer(reference.sha256)
        if pointer.exists() and self.remote_blob(reference.sha256).exists():
            self.verify(reference)
            return reference
        source = pointer.with_suffix("")
        atomic_write(source, body)
        self.command("add", source.relative_to(self.work).as_posix())
        self.command("push", "-r", "objects", pointer.relative_to(self.work).as_posix())
        self.verify(reference)
        return reference

