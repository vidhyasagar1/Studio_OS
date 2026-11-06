"""Pydantic schema for agent definitions (YAML). A definition is configuration, NOT a running AI."""
from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field, field_validator

from ..core.models import AgentStatus
from ..core.permissions import validate_permissions


def _nonempty(items: list[str], what: str) -> list[str]:
    items = [i.strip() for i in items if i and i.strip()]
    if not items:
        raise ValueError(f"{what} must not be empty")
    return items


class AgentDefinition(BaseModel):
    id: str = Field(pattern=r"^[a-z][a-z0-9_]{1,63}$")
    name: str = Field(min_length=1, max_length=120)
    department: str = Field(min_length=1)
    role: str = Field(min_length=1)
    mission: str = Field(min_length=10)
    responsibilities: list[str]
    required_inputs: list[str]
    expected_outputs: list[str]
    instructions: str = ""                 # resolved from instructions_file (or inline)
    instructions_file: Optional[str] = None
    acceptance_criteria: list[str]
    capabilities: list[str]
    required_context: list[str]
    quality_requirements: list[str]
    permissions: list[str]
    status: AgentStatus = AgentStatus.ACTIVE
    version: str = Field(pattern=r"^\d+\.\d+\.\d+$")

    @field_validator("responsibilities")
    @classmethod
    def _resp(cls, v):
        return _nonempty(v, "responsibilities")

    @field_validator("required_inputs")
    @classmethod
    def _inp(cls, v):
        return _nonempty(v, "required_inputs")

    @field_validator("expected_outputs")
    @classmethod
    def _out(cls, v):
        return _nonempty(v, "expected_outputs")

    @field_validator("acceptance_criteria")
    @classmethod
    def _acc(cls, v):
        return _nonempty(v, "acceptance_criteria")

    @field_validator("capabilities")
    @classmethod
    def _caps(cls, v):
        return _nonempty(v, "capabilities")

    @field_validator("required_context")
    @classmethod
    def _ctx(cls, v):
        return _nonempty(v, "required_context")

    @field_validator("quality_requirements")
    @classmethod
    def _qual(cls, v):
        return _nonempty(v, "quality_requirements")

    @field_validator("permissions")
    @classmethod
    def _perm(cls, v):
        return validate_permissions(v)

    def model_post_init(self, __context) -> None:
        if not self.instructions.strip() and not self.instructions_file:
            raise ValueError("an agent needs instructions or an instructions_file")
