from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Tier = Literal["A0", "A1", "A2", "A3"]
Layer = Literal["D0", "D1", "D2", "D3"]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class ColumnMeta(StrictModel):
    definition: str | None = Field(default=None, max_length=2000)
    unit: str | None = Field(default=None, max_length=100)
    aliases: list[str] = Field(default_factory=list, max_length=30)
    review_status: Literal["unreviewed", "confirmed"] = "unreviewed"


class Column(ColumnMeta):
    variable_id: str
    revision: int
    physical_name: str
    physical_type: Literal["string", "integer", "decimal"]
    missing_semantics: Literal["empty_cell_is_null"] = "empty_cell_is_null"


class SnapshotFile(StrictModel):
    file_role: Literal["authority"] = "authority"
    logical_path: str
    object_id: str
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    size_bytes: int = Field(ge=0)


class Source(StrictModel):
    source_id: str
    locator: str
    rights_note: str


class SnapshotRef(StrictModel):
    dataset_id: str
    snapshot_id: str


class Manifest(StrictModel):
    schema_version: Literal[1] = 1
    snapshot_id: str
    dataset_id: str
    version: int = Field(ge=1)
    parent_id: str | None
    data_layer: Layer
    access_tier: Literal["A0"] = "A0"
    synthetic: bool
    grain: str
    key_fields: list[str]
    files: list[SnapshotFile] = Field(min_length=1, max_length=1)
    columns: list[Column]
    source_refs: list[Source]
    input_snapshot_refs: list[SnapshotRef] = Field(default_factory=list)
    transform_ref: str | None = None
    dictionary_hash: str = Field(pattern=r"^[a-f0-9]{64}$")


class KeySpec(StrictModel):
    key_fields: list[str] = Field(min_length=1, max_length=20)


class ImportDataset(StrictModel):
    file_token: str = Field(min_length=1, max_length=80)
    name: str = Field(min_length=1, max_length=200)
    data_layer: Layer
    access_tier: Tier
    synthetic: bool
    grain: Literal["panel", "opaque"]
    key_spec: KeySpec | None = None
    columns_meta: dict[str, ColumnMeta] = Field(default_factory=dict)
    source_note: str = Field(min_length=1, max_length=2000)

