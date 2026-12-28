from contextlib import closing
from hashlib import file_digest
import json
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
import time

from argoism.auth import identity, local_token, owner, token_digest
from argoism.core import Problem, audit, canonical, journal, relative_path, uid
from argoism.datasets import for_actor
from argoism.storage import DvcBackend, ObjectRef, atomic_write


def file_hash(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def backup_error():
    return Problem(409, "BACKUP_INTEGRITY", "Backup integrity verification failed")


def copy_tree(source, target):
    if not source.exists():
        return
    if not source.is_dir() or source.is_symlink() or source.is_junction():
        raise backup_error()
    for directory, folders, files in os.walk(source, followlinks=False):
        current = Path(directory)
        if current.name == ".dvc":
            folders[:] = [name for name in folders if name not in {"cache", "tmp"}]
        folders[:] = [name for name in folders if name != "site-cache"]
        for name in folders + files:
            candidate = current / name
            if candidate.is_symlink() or candidate.is_junction():
                raise backup_error()
        for name in files:
            old = current / name
            new = target / old.relative_to(source)
            new.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(old, new)


def backup_instance(ledger, header, key):
    with ledger.connection(write=True) as sql:
        actor = owner(identity(sql, header))
        def make(operation):
            if sql.execute("SELECT 1 FROM runs WHERE state='running' LIMIT 1").fetchone():
                raise Problem(409, "RUN_ACTIVE", "Retry backup after active runs finish", retryable=True)
            identity_config = sql.execute("SELECT space_config_json FROM principals WHERE id=?", (actor.id,)).fetchone()[0]
            config = json.loads(identity_config)
            repo = for_actor(ledger, sql, actor)
            for obj in sql.execute("SELECT * FROM storage_objects WHERE state='sealed'"):
                backend = DvcBackend(repo.root, obj["security_domain"], obj["retention_domain"])
                backend.verify(ObjectRef(obj["sha256"], obj["size_bytes"]))
            archives = ledger.root / "backups"
            archives.mkdir(exist_ok=True)
            identifier = uid()
            source = Path(tempfile.mkdtemp(prefix=".assembling-", dir=archives))
            started = time.monotonic()
            try:
                if ledger.team:
                    from argoism.portable import freeze
                    freeze(sql, source)
                else:
                    with closing(sqlite3.connect(ledger.path)) as live, closing(sqlite3.connect(source / "argoism.sqlite")) as frozen:
                        live.backup(frozen)
                        if frozen.execute("PRAGMA foreign_key_check").fetchall():
                            raise backup_error()
                for path in (config["data_root"], config["workspace_root"], "views", "jobs"):
                    rel = relative_path(path)
                    copy_tree(ledger.root / rel, source / rel)
                entries = [{"path": file.relative_to(source).as_posix(), "sha256": file_hash(file),
                            "size": file.stat().st_size} for file in sorted(source.rglob("*")) if file.is_file()]
                manifest = {"schema_version": 1, "backup_id": identifier, "files": entries}
                if ledger.team:
                    manifest["engine"] = "postgresql"
                atomic_write(source / "manifest.json", canonical(manifest).encode("utf-8"))
                destination = archives / identifier
                source.rename(destination)
            finally:
                if source.exists():
                    shutil.rmtree(source)
            size = sum(entry["size"] for entry in entries) + (destination / "manifest.json").stat().st_size
            audit(sql, actor, "backup_created", identifier, operation, {"size_bytes": size})
            return {"backup_id": identifier, "backup_path": f"backups/{identifier}", "size_bytes": size,
                    "elapsed_seconds": round(time.monotonic() - started, 3)}
        return journal(sql, actor.id, "backup.create", key, {}, make)


def restore_instance(backup, destination):
    started = time.monotonic()
    backup, destination = Path(backup).resolve(), Path(destination).resolve()
    if (destination.is_relative_to(backup) or backup.is_relative_to(destination) or
        (destination.exists() and (not destination.is_dir() or next(destination.iterdir(), None) is not None))):
        raise Problem(409, "RESTORE_DESTINATION", "Restore requires an independent empty directory")
    content = json.loads((backup / "manifest.json").read_text(encoding="utf-8"))
    if content.get("schema_version") != 1:
        raise backup_error()
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".argoism-restore-", dir=destination.parent) as temp:
        root = Path(temp) / "instance"
        root.mkdir()
        seen = set()
        for entry in content["files"]:
            rel = relative_path(entry["path"])
            raw, copy = backup / rel, root / rel
            if (not raw.resolve().is_relative_to(backup) or raw.is_symlink() or raw.is_junction()
                or not raw.is_file() or rel in seen or rel.name in {"owner.token", "worker.lock", "team.schema", "team.ready"}):
                raise backup_error()
            seen.add(rel)
            copy.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(raw, copy)
            if copy.stat().st_size != entry["size"] or file_hash(copy) != entry["sha256"]:
                raise backup_error()
        with closing(sqlite3.connect(root / "argoism.sqlite")) as sql:
            sql.row_factory = sqlite3.Row
            sql.execute("PRAGMA foreign_keys=ON")
            if sql.execute("PRAGMA integrity_check").fetchone()[0] != "ok" or sql.execute("PRAGMA foreign_key_check").fetchall():
                raise backup_error()
            actor = sql.execute("SELECT id,space_config_json FROM principals WHERE kind='owner'").fetchone()
            if not actor:
                raise backup_error()
            config = json.loads(actor["space_config_json"])
            for obj in sql.execute("SELECT * FROM storage_objects WHERE state='sealed'"):
                backend = DvcBackend(root / relative_path(config["data_root"]), obj["security_domain"], obj["retention_domain"])
                backend.verify(ObjectRef(obj["sha256"], obj["size_bytes"]))
            from .account62 import clear_restored
            clear_restored(sql)
            sql.execute("UPDATE principals SET owner_token_digest=? WHERE id=?", (token_digest(local_token(root)), actor["id"]))
            sql.commit()
            verified = sql.execute("SELECT count(*) FROM storage_objects WHERE state='sealed'").fetchone()[0]
        if content.get("engine") == "postgresql":
            from argoism.portable import thaw
            thaw(root)
        from argoism.core import now
        atomic_write(root / "r4_restored.json", canonical({"backup_id": content["backup_id"], "restored_at": now()}).encode("utf-8"))
        if destination.exists():
            destination.rmdir()
        root.rename(destination)
    return {"backup_id": content["backup_id"], "verified_objects": verified, "verified_files": len(seen),
            "elapsed_seconds": round(time.monotonic() - started, 3)}
