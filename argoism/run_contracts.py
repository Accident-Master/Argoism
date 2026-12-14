from pathlib import Path
import sys
from typing import Literal
from pydantic import Field
from argoism.access_contracts import Selector
from argoism.contracts import StrictModel, Tier
from argoism.core import sha


def environment():
    lock = Path(__file__).resolve().parents[1] / "uv.lock"
    return {"runner_type": "python", "python_version": sys.version.split()[0],
            "dependency_lock_hash": sha(lock.read_bytes())}

class RunInput(StrictModel):
    name: str = Field(pattern=r"^[A-Za-z0-9_-]{1,40}$")
    snapshot_id: str
    grant_id: str
    selector: Selector
    view_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    dictionary_hash: str = Field(pattern=r"^[0-9a-f]{64}$")

class EnvironmentLock(StrictModel):
    python_version: str
    dependency_lock_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    runner_type: Literal["python"]


class ResearchDependencies(StrictModel):
    values: list[str] = Field(default_factory=list,max_length=128)
    sample: list[str] = Field(default_factory=list,max_length=128)
    mentions: list[str] = Field(default_factory=list,max_length=128)
    unknown: bool = False

class RunRequest(StrictModel):
    schema_version: Literal[1]
    session_id: str
    checkpoint_id: str
    code_bundle_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    mode: Literal["exploration", "formal"]
    entrypoint_script: str
    inputs: list[RunInput] = Field(min_length=1, max_length=8)
    environment_lock: EnvironmentLock
    output_paths: list[Literal["result.json"]] = Field(min_length=1, max_length=1)
    requested_purpose: str
    seed: int | None
    idempotency_key: str = Field(min_length=1, max_length=160)
    access_tier: Tier = "A0"
    research_dependencies: dict[str,ResearchDependencies] | None = Field(default=None,exclude_if=lambda value:value is None)


class StataEnvironmentLock(StrictModel):
    runner_type: Literal["stata"]
    version: str
    edition: str
    binary_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    adapter_version: int
    template_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    timeout_seconds: int = Field(ge=1, le=600)


class StataRunRequest(RunRequest):
    environment_lock: StataEnvironmentLock

class RunConfirm(StrictModel):
    expected_input_hash: str
    expected_code_hash: str
    expected_env_hash: str

class Accept(StrictModel):
    expected_receipt_hash: str
    decision: Literal["accepted", "rejected"]
    reason: str = Field(min_length=1, max_length=1000)
