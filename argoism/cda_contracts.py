from typing import Literal

from pydantic import Field

from argoism.contracts import StrictModel


class ComparisonAccess(StrictModel):
    session_id: str
    authority_grant_id: str
    external_grant_id: str


class SnapshotSelection(StrictModel):
    authority_snapshot_id: str
    external_snapshot_id: str


class SnapshotPair(ComparisonAccess, SnapshotSelection):
    pass


class FieldPair(StrictModel):
    authority_field: str
    external_field: str


class Tolerance(StrictModel):
    absolute: str = Field(default="0", max_length=80)
    relative: str = Field(default="0.005", max_length=80)
    near_zero: str = Field(default="0.000001", max_length=80)


class Measure(FieldPair):
    policy: Literal["numeric", "integer_exact"] = "numeric"
    tolerance: Tolerance = Field(default_factory=Tolerance)


class PerCapita(StrictModel):
    numerator: str
    denominator: str
    city: str
    from_year: int
    to_year: int


class ConfirmAlignment(SnapshotPair):
    keys: list[FieldPair] = Field(min_length=1, max_length=20)
    measures: list[Measure] = Field(min_length=1, max_length=32)
    reason: str = Field(min_length=1, max_length=1000)
    analysis: PerCapita | None = None


class FillCell(StrictModel):
    key: dict[str, str]
    measure: str = Field(min_length=1)


class Adoption(ComparisonAccess):
    expected_report_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    fill: list[FillCell] = Field(default_factory=list, max_length=2000)
    add: list[dict[str, str]] = Field(default_factory=list, max_length=2000)
    reason: str = Field(min_length=1, max_length=1000)


class SubmitAnalysis(ComparisonAccess):
    mode: Literal["exploration", "formal"]
    expected_snapshot_id: str
    expected_report_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
