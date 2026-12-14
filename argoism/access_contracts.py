from typing import Literal
from pydantic import Field
from argoism.contracts import SnapshotRef, StrictModel

Scope = Literal["catalog", "data", "workspace", "change", "run"]
Scalar = str | int

class KeyFilter(StrictModel):
    field: str
    operator: Literal["eq", "in", "between"]
    value: Scalar | list[Scalar]

class Selector(StrictModel):
    schema_version: Literal[1] = 1
    type: Literal["table"] = "table"
    columns: list[str] = Field(min_length=1, max_length=160)
    key_filters: list[KeyFilter] = Field(default_factory=list, max_length=24)
    purpose: str
    destination: str
    limit: int | None = Field(default=None, gt=0, le=100000)

class Bindings(StrictModel):
    bindings: list[SnapshotRef] = Field(min_length=1, max_length=30)

class Session(Bindings):
    purpose: str = Field(min_length=1, max_length=200)
    exploration_execution_policy: Literal["auto_run_trusted_a0", "require_confirm_each_run"] = "auto_run_trusted_a0"

class Rebind(Bindings):
    expected_revision: int

class Delegate(StrictModel):
    requested_scope: list[Scope] = Field(min_length=1, max_length=5)
    expires_at: str

class Grant(StrictModel):
    principal_id: str
    session_id: str
    snapshot_id: str
    capability: Literal["discover", "describe", "download", "compute"]
    selector: Selector
    purpose: str
    destination: str
    expires_at: str

class Prepare(StrictModel):
    session_id: str
    grant_id: str
    snapshot_id: str
    selector: Selector
    mode: Literal["exploration", "formal"] = "exploration"

class Checkpoint(StrictModel):
    workspace_id: str
    expected_head: str | None = None
