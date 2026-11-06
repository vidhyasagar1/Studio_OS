"""Shared enums and Pydantic models. Row dicts map directly onto these via Model(**row)."""
from __future__ import annotations

from enum import Enum
from typing import Any, Optional

from pydantic import BaseModel, Field


ALLOWED_CURRENCIES = frozenset({"USD", "EUR", "GBP", "CAD", "AUD", "JPY", "CHF", "SEK"})


# --------------------------------------------------------------------- enums
class TaskStatus(str, Enum):
    DRAFT = "draft"
    PENDING = "pending"
    BLOCKED = "blocked"
    READY = "ready"
    ASSIGNED = "assigned"
    IN_PROGRESS = "in_progress"
    REVIEW = "review"
    REVISION_REQUIRED = "revision_required"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


TERMINAL_STATUSES = {TaskStatus.COMPLETED, TaskStatus.CANCELLED}


class TaskPriority(str, Enum):
    LOW = "low"
    NORMAL = "normal"
    HIGH = "high"
    CRITICAL = "critical"


PRIORITY_RANK = {TaskPriority.CRITICAL: 0, TaskPriority.HIGH: 1,
                 TaskPriority.NORMAL: 2, TaskPriority.LOW: 3}


class ActionCategory(str, Enum):
    PURCHASE = "purchase"
    PAID_SUBSCRIPTION = "paid_subscription"
    EXTERNAL_PUBLISH = "external_publish"
    DESTRUCTIVE_OP = "destructive_op"
    PRODUCTION_RELEASE = "production_release"
    PROTECTED_GIT_OPERATION = "protected_git_operation"


class ApprovalStatus(str, Enum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    EXPIRED = "expired"


class AgentStatus(str, Enum):
    ACTIVE = "active"
    INACTIVE = "inactive"


class BudgetKind(str, Enum):
    PLANNED = "planned"
    ACTUAL = "actual"


class BudgetCategory(str, Enum):
    SUBSCRIPTION = "subscription"
    API = "api"
    ASSET = "asset"
    SERVICE = "service"
    OTHER = "other"


class RunStatus(str, Enum):
    INITIALIZED = "initialized"
    RUNNING = "running"
    PAUSED = "paused"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class ExecutionStatus(str, Enum):
    SCHEDULED = "scheduled"
    AWAITING_HUMAN = "awaiting_human"
    EXECUTED = "executed"
    FAILED = "failed"
    TIMED_OUT = "timed_out"


class MemoryScope(str, Enum):
    STUDIO = "studio"
    PROJECT = "project"
    AGENT = "agent"


# -------------------------------------------------------------------- models
class Project(BaseModel):
    id: int
    uid: str = ""
    name: str
    description: str = ""
    status: str = "active"
    approved_budget: Optional[float] = None
    unity_path: Optional[str] = None
    is_demo: bool = False
    created_at: str = ""


class Task(BaseModel):
    id: int
    uid: str = ""
    project_id: int
    title: str = Field(min_length=1)
    description: str = ""
    status: TaskStatus = TaskStatus.DRAFT
    priority: TaskPriority = TaskPriority.NORMAL
    assignee_agent_id: Optional[str] = None
    acceptance_criteria: list[str] = Field(default_factory=list)
    deliverables: list[str] = Field(default_factory=list)
    due_date: Optional[str] = None
    approval_category: Optional[ActionCategory] = None
    gate_approval_id: Optional[int] = None
    result: str = ""
    created_at: str = ""
    updated_at: str = ""


class TaskHistoryEntry(BaseModel):
    id: int
    task_id: int
    from_status: Optional[str] = None
    to_status: str
    actor: str
    note: str = ""
    at: str


class Approval(BaseModel):
    id: int
    uid: str = ""
    category: ActionCategory
    subject: str
    details: str = ""
    task_id: Optional[int] = None
    status: ApprovalStatus = ApprovalStatus.PENDING
    requested_by: str
    decided_by: Optional[str] = None
    decision_note: str = ""
    consumed: bool = False
    project_id: Optional[int] = None
    max_amount: Optional[float] = None
    currency: Optional[str] = None
    revoked_at: Optional[str] = None
    revoked_by: Optional[str] = None
    revocation_reason: str = ""
    created_at: str = ""
    expires_at: str = ""
    decided_at: Optional[str] = None

    @property
    def revoked(self) -> bool:
        return self.revoked_at is not None


class BudgetEntry(BaseModel):
    id: int
    project_id: int
    task_id: Optional[int] = None
    kind: BudgetKind
    category: BudgetCategory = BudgetCategory.OTHER
    amount: float = Field(ge=0)
    currency: str = "USD"
    reference: Optional[str] = None
    recorded_by: str = ""
    description: str = ""
    approval_id: Optional[int] = None
    created_at: str = ""


class BudgetSummary(BaseModel):
    project_id: int
    currency: Optional[str] = None
    approved: Optional[float] = None
    planned: float = 0.0
    actual: float = 0.0
    remaining: Optional[float] = None
    by_category: dict[str, float] = Field(default_factory=dict)
    over_budget: bool = False
    planned_exceeds_approved: bool = False


class AuditEntry(BaseModel):
    id: int
    at: str
    actor: str
    actor_type: str
    category: str
    action: str
    entity_type: str = ""
    entity_id: str = ""
    actor_verified: bool = False
    details: dict[str, Any] = Field(default_factory=dict)


class MemoryEntry(BaseModel):
    id: int
    scope: MemoryScope
    project_id: Optional[int] = None
    agent_id: Optional[str] = None
    category: str
    key: str = Field(min_length=1)
    title: str = ""
    content: str = ""
    tags: list[str] = Field(default_factory=list)
    version: int = 1
    trust: str = "human"
    provenance: dict[str, Any] = Field(default_factory=dict)
    created_at: str = ""
    updated_at: str = ""


class MemoryVersion(BaseModel):
    id: int
    entry_id: int
    version: int
    title: str = ""
    content: str = ""
    updated_by: str = ""
    note: str = ""
    provenance: dict[str, Any] = Field(default_factory=dict)
    at: str = ""


class WorkflowRun(BaseModel):
    id: int
    uid: str = ""
    workflow_id: str
    project_id: int
    status: RunStatus = RunStatus.INITIALIZED
    mode: str = "planning_only"
    created_by: str = ""
    created_at: str = ""
    updated_at: str = ""


class WorkflowEvent(BaseModel):
    id: int
    run_id: int
    at: str
    event: str
    stage_id: Optional[str] = None
    actor: str = ""
    details: dict[str, Any] = Field(default_factory=dict)


class ExecutionRecord(BaseModel):
    id: int
    uid: str = ""
    task_id: int
    agent_id: str
    provider: str
    model: str = ""
    status: ExecutionStatus = ExecutionStatus.SCHEDULED
    ai_executed: bool = False
    prompt: str = ""
    output: str = ""
    error: str = ""
    usage: dict[str, Any] = Field(default_factory=dict)
    scheduled_by: str = ""
    attested_by: Optional[str] = None
    verified: bool = False
    verified_by: Optional[str] = None
    verification_note: str = ""
    created_at: str = ""
    finished_at: Optional[str] = None
    verified_at: Optional[str] = None


class UnityBuild(BaseModel):
    id: int
    project_id: int
    version: str
    platform: str = "StandaloneWindows64"
    status: str
    evidence_path: str = ""
    recorded_by: str = ""
    notes: str = ""
    created_at: str = ""


class UnityTestRun(BaseModel):
    id: int
    project_id: int
    source_file: str
    total: int = 0
    passed: int = 0
    failed: int = 0
    skipped: int = 0
    ingested_by: str = ""
    created_at: str = ""
