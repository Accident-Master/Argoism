from typing import Annotated, Literal

from pydantic import Field, model_validator

from argoism.access_contracts import Selector
from argoism.contracts import Manifest, StrictModel
from argoism.format_contracts import FormatFile, TypedColumn
from argoism.research_structure import Structure


Name = Annotated[str, Field(min_length=1, max_length=128)]


class SourceLock(StrictModel):
    snapshot_id: str
    structure: Structure
    grant_id: str | None = None
    selector: Selector | None = None


class Join(StrictModel):
    op: Literal["join"]
    source: Name
    left: list[Name] = Field(min_length=1, max_length=20)
    right: list[Name] = Field(min_length=1, max_length=20)
    how: Literal["left","inner"]
    cardinality: Literal["1:1","m:1"]
    columns: dict[Name,Name] = Field(min_length=1, max_length=128)


class Select(StrictModel):
    op: Literal["select"]
    columns: dict[Name,Name] = Field(min_length=1, max_length=128)


class Filter(StrictModel):
    op: Literal["filter"]
    field: Name
    comparison: Literal["not_null","eq"]
    value: str | int | bool | None = None


class Numeric(StrictModel):
    op: Literal["scale","ratio"]
    field: Name
    output: Name
    from_unit: Name
    unit: str = Field(min_length=1, max_length=100)
    factor: str = Field(max_length=48, pattern=r"^-?[0-9]+(?:\.[0-9]+)?$")
    denominator: Name | None = None
    denominator_unit: Name | None = None
    scale: int = Field(default=6, ge=0, le=12)

    @model_validator(mode="after")
    def division(self):
        if (self.op == "ratio") != bool(self.denominator and self.denominator_unit):
            raise ValueError("Declare both denominator and unit for a ratio")
        if self.op == "scale" and (self.denominator or self.denominator_unit):
            raise ValueError("Scale has no denominator")
        return self


class Lag(StrictModel):
    op: Literal["lag_year"]
    field: Name
    output: Name
    entity: list[Name] = Field(min_length=1, max_length=19)
    year: Name


class Weighted(StrictModel):
    op: Literal["weighted"]
    cohort: Name
    wave: Name
    value: Name
    cell_weight_col: Name
    output: Name = "weighted_mean"
    scale: int = Field(default=6, ge=0, le=12)


Step = Annotated[Join | Select | Filter | Numeric | Lag | Weighted, Field(discriminator="op")]


class Recipe(StrictModel):
    script_version: Literal[1] = 1
    inputs: list[Name] = Field(min_length=1, max_length=8)
    primary: Name
    steps: list[Step] = Field(min_length=1, max_length=24)
    output_structure: Structure


class ScriptChange(StrictModel):
    kind: Literal["script"] = "script"
    name: Name
    reason: str = Field(min_length=1, max_length=2000)
    dataset_id: str | None = None
    base_snapshot_id: str | None = None
    session_id: str | None = None
    recipe: Recipe
    sources: dict[Name,SourceLock] = Field(min_length=1, max_length=8)

    @model_validator(mode="after")
    def references(self):
        if bool(self.dataset_id) != bool(self.base_snapshot_id):
            raise ValueError("Supply both target identifiers or neither")
        if sorted(self.recipe.inputs) != sorted(self.sources) or self.recipe.primary not in self.sources:
            raise ValueError("Source roles must match the recipe")
        if {self.recipe.primary, *(step.source for step in self.recipe.steps if isinstance(step,Join))} != set(self.sources):
            raise ValueError("The script must use each declared input")
        return self


class PublishScript(StrictModel):
    expected_base: str | None = None
    expected_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    accept_loss: bool = False
    reason: str = Field(min_length=1, max_length=2000)


class ResearchManifest(Manifest):
    schema_version: Literal[3] = 3
    data_layer: Literal["D2"] = "D2"
    source_format: Literal["recipe"] = "recipe"
    storage_format: Literal["parquet"] = "parquet"
    partition_by: Literal[None] = None
    files: list[FormatFile] = Field(min_length=2, max_length=2)
    columns: list[TypedColumn] = Field(min_length=1, max_length=128)
    row_count: int = Field(ge=1, le=50000)
    structure: Structure
    recipe_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    lock_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    content_hash: str = Field(pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def typed_files(self):
        if ([(f.logical_path,f.file_role) for f in self.files] != [("data.parquet","authority"),("metadata.json","metadata")]
            or any(f.partition_value is not None for f in self.files) or not self.input_snapshot_refs):
            raise ValueError("Research snapshots require the typed table, a lock and published sources")
        return self
