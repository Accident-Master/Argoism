from typing import Literal

from pydantic import Field, model_validator

from argoism.contracts import ColumnMeta, Manifest, StrictModel, Tier


SourceFormat = Literal["xlsx", "parquet", "jsonl", "dta"]
FieldType = Literal["string", "integer", "decimal", "boolean", "float", "date", "timestamp"]


class TypedColumn(ColumnMeta):
    variable_id: str
    revision: int = 1
    physical_name: str
    physical_type: FieldType
    encoding: str
    missing_semantics: Literal["null", "stata_native"] = "null"


class FormatFile(StrictModel):
    file_role: Literal["authority", "metadata"] = "authority"
    logical_path: str
    object_id: str
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    size_bytes: int = Field(ge=0)
    partition_value: int | None = None


class FormatManifest(Manifest):
    schema_version: Literal[2] = 2
    files: list[FormatFile] = Field(min_length=1, max_length=131)
    columns: list[TypedColumn]
    source_format: SourceFormat
    row_count: int = Field(ge=0)
    partition_by: str | None = None
    storage_format: Literal["original", "parquet"]
    transform_config: dict = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_files(self):
        authority = [item for item in self.files if item.file_role == "authority"]
        if not authority or len({item.logical_path for item in self.files}) != len(self.files):
            raise ValueError("Invalid snapshot files")
        metadata = [item for item in self.files if item.file_role == "metadata"]
        if self.storage_format == 'original':
            if self.data_layer != 'D0' or self.columns or self.key_fields or self.input_snapshot_refs or metadata:
                raise ValueError('Invalid original source snapshot')
        elif self.data_layer != 'D1' or self.row_count < 1 or not self.key_fields or len(metadata) != 1 or len(self.input_snapshot_refs) != 1:
            raise ValueError('Invalid typed analysis snapshot')
        if self.partition_by is None:
            if len(authority) != 1 or authority[0].partition_value is not None:
                raise ValueError("Expected one unpartitioned object")
        else:
            years = [item.partition_value for item in authority]
            if None in years or len(set(years)) != len(years) or self.partition_by not in self.key_fields:
                raise ValueError("Invalid annual partition index")
        return self


class ImportOptions(StrictModel):
    sheet: str | None = Field(default=None, max_length=31)
    header_row: int = Field(default=1, ge=1, le=50000)
    key_fields: list[str] = Field(default_factory=list, max_length=20)
    types: dict[str, Literal["string", "integer", "decimal", "boolean", "float", "date"]] = Field(default_factory=dict)
    partition_by: str | None = None


class FormatSource(StrictModel):
    file_token: str | None = Field(default=None, min_length=1, max_length=80)
    d0_snapshot_id: str | None = Field(default=None, min_length=1, max_length=80)
    name: str = Field(min_length=1, max_length=200)
    source_note: str = Field(min_length=1, max_length=2000)
    access_tier: Tier = "A0"
    synthetic: bool
    options: ImportOptions = Field(default_factory=ImportOptions)

    @model_validator(mode="after")
    def source_is_unambiguous(self):
        if bool(self.file_token) == bool(self.d0_snapshot_id):
            raise ValueError("Provide an upload or an original snapshot")
        return self


class FormatConfirm(FormatSource):
    expected_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
