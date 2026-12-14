from typing import Annotated, Literal

from pydantic import AliasChoices, Field, TypeAdapter

from argoism.cda_contracts import FillCell
from argoism.contracts import SnapshotRef, StrictModel


class ChangeBase(StrictModel):
    dataset_id: str
    base_snapshot_id: str
    reason: str = Field(min_length=1, max_length=2000)


class Edit(StrictModel):
    key: dict[str, str | int]
    column: str
    value: str | int | float | None


class PatchChange(ChangeBase):
    kind: Literal["patch"]
    edits: list[Edit] = Field(min_length=1, max_length=2000, validation_alias=AliasChoices("patch_or_file_token", "edits"))


class CDAOrigin(StrictModel):
    alignment_id: str
    report_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    external: SnapshotRef
    # Existing candidates may have recorded row-only selections.
    filled: list[FillCell | dict[str, str]]
    added: list[dict[str, str]]


class FileChange(ChangeBase):
    kind: Literal["file"]
    file_token: str = Field(validation_alias=AliasChoices("patch_or_file_token", "file_token"))
    cda_origin: CDAOrigin | None = None


class ColumnUpdate(StrictModel):
    definition: str | None = Field(default=None, max_length=2000)
    unit: str | None = Field(default=None, max_length=100)
    aliases: list[str] = Field(default_factory=list, max_length=30)
    review_status: Literal["unreviewed", "confirmed"] = "unreviewed"


class MetadataChange(ChangeBase):
    kind: Literal["metadata_only"]
    columns_meta: dict[str, ColumnUpdate] = Field(min_length=1)


class RestoreChange(ChangeBase):
    kind: Literal["restore_candidate"]
    target_snapshot_id: str


Change = Annotated[PatchChange | FileChange | MetadataChange | RestoreChange, Field(discriminator="kind")]
change_payload = TypeAdapter(Change)


class Restore(StrictModel):
    target_snapshot_id: str
    current_base: str
    reason: str = Field(default="Restore a published snapshot", min_length=1, max_length=2000)


class Confirm(StrictModel):
    expected_impact: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$", exclude_if=lambda value: value is None)
    expected_base: str
    expected_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    reason: str = Field(min_length=1, max_length=2000)
