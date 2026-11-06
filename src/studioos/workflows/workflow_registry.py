"""Workflow definitions: load, validate (unique ids, known deps, acyclic) and register."""
from __future__ import annotations

from pathlib import Path
from typing import Optional

import yaml
from pydantic import BaseModel, Field, ValidationError, field_validator

from ..core.exceptions import NotFoundError, ValidationFailed
from ..core.models import ActionCategory, TaskPriority

DEFINITIONS_DIR = Path(__file__).parent / "definitions"


class StageDefinition(BaseModel):
    id: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    name: str
    agent: str
    description: str = ""
    deliverables: list[str] = Field(default_factory=list)
    acceptance_criteria: list[str]
    depends_on: list[str] = Field(default_factory=list)
    priority: TaskPriority = TaskPriority.NORMAL
    max_retries: Optional[int] = Field(default=None, ge=0, le=10)
    approval_category: Optional[ActionCategory] = None

    @field_validator("acceptance_criteria")
    @classmethod
    def _crit(cls, v):
        if not v:
            raise ValueError("each stage needs acceptance criteria")
        return v


class WorkflowDefinition(BaseModel):
    id: str = Field(pattern=r"^[A-Z][A-Z0-9_]*$")
    name: str
    version: str = Field(pattern=r"^\d+\.\d+\.\d+$")
    description: str = ""
    max_retries: int = Field(default=2, ge=0, le=10)
    stages: list[StageDefinition] = Field(min_length=1)

    def stage(self, stage_id: str) -> StageDefinition:
        for s in self.stages:
            if s.id == stage_id:
                return s
        raise NotFoundError(f"stage '{stage_id}' not in workflow {self.id}")

    def topological_stages(self) -> list[StageDefinition]:
        done: set[str] = set()
        order: list[StageDefinition] = []
        remaining = list(self.stages)
        while remaining:
            layer = [s for s in remaining if set(s.depends_on) <= done]
            if not layer:
                raise ValidationFailed(f"workflow {self.id} has a dependency cycle")
            order.extend(layer)
            done.update(s.id for s in layer)
            remaining = [s for s in remaining if s.id not in done]
        return order

    def validate_structure(self) -> None:
        ids = [s.id for s in self.stages]
        if len(ids) != len(set(ids)):
            raise ValidationFailed(f"workflow {self.id}: duplicate stage ids")
        for s in self.stages:
            for d in s.depends_on:
                if d not in ids:
                    raise ValidationFailed(f"workflow {self.id}: stage '{s.id}' depends on unknown '{d}'")
        self.topological_stages()


class WorkflowRegistry:
    def __init__(self, definitions_dir: Optional[Path] = None, agent_registry=None):
        self.definitions_dir = Path(definitions_dir) if definitions_dir else DEFINITIONS_DIR
        self.agent_registry = agent_registry
        self._defs: dict[str, WorkflowDefinition] = {}

    def parse_file(self, path: Path) -> WorkflowDefinition:
        try:
            data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
            wf = WorkflowDefinition(**data)
        except (yaml.YAMLError, ValidationError, TypeError) as e:
            raise ValidationFailed(f"invalid workflow definition {Path(path).name}: {e}") from e
        wf.validate_structure()
        return wf

    def register(self, wf: WorkflowDefinition) -> WorkflowDefinition:
        wf.validate_structure()
        if self.agent_registry is not None:
            for s in wf.stages:
                self.agent_registry.get(s.agent)  # raises NotFoundError for unknown agents
        self._defs[wf.id] = wf
        return wf

    def load_directory(self, directory: Optional[Path] = None) -> list[WorkflowDefinition]:
        base = Path(directory or self.definitions_dir)
        if not base.is_dir():
            raise ValidationFailed(f"workflow definitions directory not found: {base}")
        return [self.register(self.parse_file(p)) for p in sorted(base.glob("*.yaml"))]

    def get(self, workflow_id: str) -> WorkflowDefinition:
        if workflow_id not in self._defs:
            raise NotFoundError(f"workflow '{workflow_id}' is not registered")
        return self._defs[workflow_id]

    def list(self) -> list[WorkflowDefinition]:
        return list(self._defs.values())
