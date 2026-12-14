from typing import Annotated, Literal, Union
from pydantic import Field, StringConstraints
from argoism.contracts import StrictModel

Name = Annotated[str,StringConstraints(strip_whitespace=True,min_length=1,max_length=180)]
Note = Annotated[str,StringConstraints(strip_whitespace=True,min_length=1,max_length=1500)]
Year = Annotated[int,Field(ge=1000,le=9999)]


class Case(StrictModel):
    kind: Literal["case"]
    title: Name
    respondent: Name
    year: Year
    access_tier: Literal["A0"]
    synthetic: bool
    rights: Note
    policy: Literal["J1","J3","private"]


class Material(StrictModel):
    kind: Literal["material"]
    case: Name
    stage: Literal["wav","draft","edited","redacted"]
    source: Name | None = None
    previous: Name | None = None
    content: str = Field(min_length=1,max_length=23000000)
    note: Note


class Anchor(StrictModel):
    kind: Literal["anchor"]
    document: Name
    start: int = Field(ge=0)
    end: int = Field(gt=0)
    start_ms: int = Field(ge=0)
    end_ms: int = Field(gt=0)
    quote: str = Field(min_length=1,max_length=4000)
    previous: Name | None = None
    reason: Note | None = None


class Book(StrictModel):
    kind: Literal["book"]
    title: Name
    codes: dict[Name,Note] = Field(min_length=1,max_length=80)
    previous: Name | None = None


class Round(StrictModel):
    kind: Literal["round"]
    book: Name
    code: Name
    anchors: list[Name] = Field(min_length=1,max_length=500)
    coders: list[Name] = Field(min_length=2,max_length=2)
    session: Name
    previous: Name | None = None


class Vote(StrictModel):
    value: Literal["yes","no","missing"]
    boundary: bool = True
    note: str = Field(default="",max_length=500)


class Ballot(StrictModel):
    kind: Literal["ballot"]
    round: Name
    votes: dict[Name,Vote] = Field(max_length=500)


class Consensus(StrictModel):
    kind: Literal["consensus"]
    round: Name
    choices: dict[Name,Literal["yes","no","missing"]] = Field(max_length=500)
    reason: Note
    previous: Name | None = None


class City(StrictModel):
    kind: Literal["city"]
    city_id: Annotated[str,StringConstraints(pattern=r"^[A-Za-z][A-Za-z0-9_-]{0,59}$")]
    name: Name
    aliases: list[Name] = Field(default_factory=list,max_length=50)
    since: Year
    until: Year
    event: Literal["stable","merge","split","uncertain"]
    predecessors: list[Name] = Field(default_factory=list,max_length=30)
    previous: Name | None = None


class Mapping(StrictModel):
    kind: Literal["mapping"]
    case: Name
    city: Name
    alias: Name
    reason: Note | None = None
    previous: Name | None = None


class Plan(StrictModel):
    kind: Literal["plan"]
    session: Name
    panel: Name
    consensus: Name
    mappings: list[Name] = Field(min_length=1,max_length=500)
    since: Year
    until: Year
    purpose: Name
    unit: Literal["case","respondent","segment"]
    audience: Literal["owner"]
    grain: Literal["city_year"]
    cardinality: Literal["1:1"]
    sampling: Note
    previous_master: Name | None = None


class Decision(StrictModel):
    kind: Literal["authorize","disclose","revoke"]
    plan: Name
    expected_hash: Name
    reason: Note


Command = Annotated[Union[Case,Material,Anchor,Book,Round,Ballot,Consensus,City,Mapping,Plan,Decision],
                    Field(discriminator="kind")]
