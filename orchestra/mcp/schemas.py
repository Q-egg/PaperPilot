"""Only data is accepted on the wire. Role, sources and network settings are server-bound."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class PublicSearch(Request):
    query: str = Field(min_length=1, max_length=500)
    limit: int = Field(default=5, ge=1, le=20)


class LocalSearch(Request):
    # A user request can contain 2,000 characters plus two earlier requests in a follow-up.
    query: str = Field(min_length=1, max_length=6100)
    limit: int = Field(default=5, ge=1, le=20)
    view: Literal["citations", "passages"] = "citations"
    rounds: int = Field(default=0, ge=0, le=2)


class Analyze(Request):
    values: list[Annotated[FiniteFloat, Field(gt=-1e100, lt=1e100)]] = Field(
        min_length=1, max_length=4096
    )


class Lookup(Request):
    cite_key: str = Field(min_length=1, max_length=160, pattern=r"^[a-zA-Z0-9_:.+-]+$")


class ToolResult(BaseModel):
    ok: bool
    data: dict | None = None
    error: str | None = None
    recovery: str | None = None
    retry_after: float | None = None
