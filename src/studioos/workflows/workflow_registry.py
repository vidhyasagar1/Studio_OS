"""Workflow definitions: load, validate (unique ids, known deps, acyclic) and register."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Literal, Optional

import yaml
from pydantic import BaseModel, Field, ValidationError, field_validator

from ..core.exceptions import NotFoundError, ValidationFailed
from ..core.models import ActionCategory, TaskPriority

DEFINITIONS_DIR = Path(__file__).parent / "definitions"


class OutcomeRule(BaseModel):
    """What a recorded outcome of a stage does to the rest of the run (outcome-based branching, decided by a human):
    continue = nothing changes; skip = cancel the listed later stages (and what depends on them) if they have not started;
    rework = redo `target` .. this stage as new tasks (bounded by max_loops) before anything after this stage can start."""
    action: Literal["continue", "skip", "rework"]
    target: Optional[str] = None
    targets: list[str] = Field(default_factory=list)
    max_loops: int = Field(default=2, ge=1, le=5)
    description: str = ""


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
    # conditional stage: {param: name, equals: value | in: [values], default: value-if-param-missing (default true)}
    run_if: Optional[dict[str, Any]] = None
    outcomes: dict[str, OutcomeRule] = Field(default_factory=dict)       # outcome name -> rule (see OutcomeRule)

    @field_validator("outcomes")
    @classmethod
    def _outcome_names(cls, v):
        for name in v:
            if not name or len(name) > 40 or not all(c.isalnum() or c in "_-" for c in name):
                raise ValueError("outcome names are 1-40 characters of letters, digits, '_' or '-'")
        return v

    @field_validator("run_if")
    @classmethod
    def _run_if(cls, v):
        if v is None:
            return v
        if not isinstance(v.get("param"), str) or not v["param"] or (("equals" in v) == ("in" in v)):
            raise ValueError("run_if needs 'param' and exactly one of 'equals' / 'in'")
        if "in" in v and not isinstance(v["in"], list):
            raise ValueError("run_if.in must be a list")
        if set(v) - {"param", "equals", "in", "default"}:
            raise ValueError("run_if allows only param, equals, in, default")
        return v

    def applies(self, parameters: dict[str, Any]) -> bool:
        """Should this stage be part of a run with these parameters?"""
        if self.run_if is None:
            return True
        val = parameters.get(self.run_if["param"], self.run_if.get("default", True))
        return val in self.run_if["in"] if "in" in self.run_if else val == self.run_if["equals"]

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

    @property
    def content_hash(self) -> str:
        return hashlib.sha256(json.dumps(self.model_dump(mode="json"), sort_keys=True).encode("utf-8")).hexdigest()[:16]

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
        for s in self.stages:
            if not s.outcomes:
                continue
            ancestors = self.ancestors(s.id)
            for name, rule in s.outcomes.items():
                if rule.action == "rework":
                    if rule.target is None or rule.target not in ids or (rule.target != s.id and rule.target not in ancestors):
                        raise ValidationFailed(f"workflow {self.id}: outcome '{name}' of '{s.id}': rework target must be this stage "
                                               "or one of its prerequisites")
                elif rule.action == "skip":
                    if not rule.targets or any(t not in ids or t == s.id or t in ancestors for t in rule.targets):
                        raise ValidationFailed(f"workflow {self.id}: outcome '{name}' of '{s.id}': skip targets must be later stages")
                elif rule.target or rule.targets:
                    raise ValidationFailed(f"workflow {self.id}: outcome '{name}' of '{s.id}': 'continue' takes no targets")

    def ancestors(self, stage_id: str) -> set[str]:
        out: set[str] = set()
        todo = list(self.stage(stage_id).depends_on)
        while todo:
            d = todo.pop()
            if d not in out:
                out.add(d)
                todo.extend(self.stage(d).depends_on)
        return out

    def descendants(self, stage_id: str) -> set[str]:
        return {s.id for s in self.stages if stage_id in self.ancestors(s.id)}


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
