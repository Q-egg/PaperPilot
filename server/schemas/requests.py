"""Public input schemas. Clients cannot submit tool names, file paths or workflow states."""
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

Identifier = Annotated[str, Field(min_length=1, max_length=96, pattern=r"^[\w][\w.-]*$")]
Section = Literal["abstract", "introduction", "related", "method", "experiments", "conclusion"]
Gate = Literal["plan", "outline", "evidence", "final"]
Version = Annotated[int, Field(ge=1)]
Short = Annotated[str, Field(min_length=1, max_length=2000)]


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, str_strip_whitespace=True)


class Ticket(Body):
    ticket: str = Field(pattern="^[0-9a-f]{64}$")


class Chat(Body):
    thread: Identifier
    text: Short
    use_model: bool = False
    confirm_cost: bool = False
    max_cost: float | None = Field(None, gt=0, le=100)


class Figure(Body):
    asset: str = Field(pattern=r"^[a-f0-9]{64}\.(jpg|png|pdf)$")
    caption: str = Field("", max_length=1000)


class Task(Body):
    task_id: Identifier | None = None
    provider: Literal["live", "demo"] = "live"
    goal: str = Field("", max_length=60000)
    experimental_log: str = Field("", max_length=300000)
    language: Literal["zh", "en"] = "zh"
    template: Literal["cvpr2025", "iclr2025"] = "cvpr2025"
    constraints: list[Short] = Field(default_factory=list, max_length=40)
    figures: list[Figure] = Field(default_factory=list, max_length=10)
    approvals: list[Gate] = Field(default_factory=list, max_length=4)
    online_search: bool = False
    use_plotting: bool = True
    confirm_cost: bool = False
    max_cost: float | None = Field(None, gt=0, le=100)
    max_rounds: int = Field(3, ge=0, le=5)
    timeout: int = Field(3600, ge=10, le=7200)
    demo_scenario: Literal["normal", "wrong_number", "unsupported"] = "normal"
    thread: Identifier | None = None
    version: Version | None = None


class Control(Body):
    version: Version
    note: str = Field("", max_length=1000)
    expected_epoch: int | None = Field(None, ge=0)


class Edit(Control):
    goal: Short | None = None
    experimental_log: str | None = Field(None, max_length=300000)
    constraints: list[Short] | None = Field(None, max_length=40)
    sections: dict[Section, Short] | None = None
    manual: dict[Section, Annotated[str, Field(max_length=80000)] | None] | None = None
    evidence_approvals: list[Annotated[str, Field(pattern="^[a-f0-9]{64}$")]] | None = Field(None, max_length=100)
    figures: list[Figure] | None = Field(None, max_length=10)


class ApplyRequest(Body):
    thread: Identifier
    version: Version
    task_id: Identifier | None = None
    plan_version: Version | None = None
    experimental_log: str = Field("", max_length=300000)
    language: Literal["zh", "en"] = "zh"
    confirm_cost: bool = False


class Search(Body):
    query: Short
    limit: int = Field(5, ge=1, le=20)
    mode: Literal["hybrid", "lexical", "dense"] = "hybrid"


class MemoryFields(Body):
    text: Short
    source: str = Field(min_length=1, max_length=255)
    source_version: str | None = Field(None, max_length=255)


class NewMemory(MemoryFields):
    key: Identifier | None = None
    expires_at: float | None = Field(None, gt=0)


class UpdateMemory(MemoryFields):
    version: Version


class Receipt(Body):
    receipt: str = Field(pattern=r"^[a-f0-9]{64}$")
    confirmed_not_executed: Literal[True]
