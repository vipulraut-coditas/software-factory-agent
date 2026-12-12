"""Pydantic models for every JSON the agents exchange."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator


def _s(v):
    return "" if v is None else str(v)


class Criterion(BaseModel):
    id: str
    text: str

    _c = field_validator("id", "text", mode="before")(_s)


class Task(BaseModel):
    id: str
    title: str
    files: list[str] = Field(default_factory=list)
    new_files: list[str] = Field(default_factory=list)
    criteria: list[str] = Field(default_factory=list)
    depends_on: list[str] = Field(default_factory=list)

    _c = field_validator("id", "title", mode="before")(_s)


class Plan(BaseModel):
    request: str = ""
    criteria: list[Criterion] = Field(default_factory=list)
    tasks: list[Task] = Field(default_factory=list)
    allowed_test_changes: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)


class FilesToRead(BaseModel):
    files: list[str] = Field(default_factory=list)


class TestFile(BaseModel):
    __test__ = False
    path: str
    content: str


class TestSpec(BaseModel):
    __test__ = False
    criterion: str
    name: str


class TestPlan(BaseModel):
    __test__ = False
    files: list[TestFile] = Field(min_length=1)
    tests: list[TestSpec] = Field(max_length=80)
    assumptions: list[str] = Field(default_factory=list)


class Finding(BaseModel):
    severity: str = "Low"
    title: str = ""
    file: str = ""
    line: int | str | None = None
    input: str = ""
    expected: str = ""
    actual: str = ""

    @field_validator("severity", mode="before")
    @classmethod
    def _sev(cls, v):
        v = str(v or "").strip().capitalize()
        return v if v in ("Critical", "High", "Medium", "Low") else "Low"

    _c = field_validator("input", "expected", "actual", "title", "file", mode="before")(_s)


class Review(BaseModel):
    findings: list[Finding] = Field(default_factory=list)


class Edit(BaseModel):
    path: str
    op: Literal["create", "patch", "overwrite"] = "patch"
    content: str = ""   # create / overwrite
    search: str = ""    # patch: exact text that occurs exactly once
    replace: str = ""   # patch


class CodeEdits(BaseModel):
    edits: list[Edit] = Field(default_factory=list)
    notes: str = ""
