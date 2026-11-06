"""Shared enums and Pydantic models. Row dicts map directly onto these via Model(**row)."""
from __future__ import annotations

from enum import Enum
from typing import Any, Optional

from pydantic import BaseModel, Field


ALLOWED_CURRENCIES = frozenset({"USD", "EUR", "GBP", "CAD", "AUD", "JPY", "CHF", "SEK", "KWD"})   # must equal core.money.EXPONENTS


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
    BUDGET_CHANGE = "budget_change"
    EXTERNAL_API_ACTIVATION = "external_api_activation"
    EXTERNAL_DATA_TRANSFER = "external_data_transfer"
    EXTERNAL_COMMUNICATION = "external_communication"


class RiskLevel(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


CATEGORY_RISK = {
    "purchase": RiskLevel.MEDIUM, "paid_subscription": RiskLevel.MEDIUM, "budget_change": RiskLevel.MEDIUM,
    "destructive_op": RiskLevel.HIGH, "protected_git_operation": RiskLevel.HIGH,
    "external_communication": RiskLevel.HIGH, "external_api_activation": RiskLevel.CRITICAL,
    "external_data_transfer": RiskLevel.CRITICAL, "external_publish": RiskLevel.CRITICAL,
    "production_release": RiskLevel.CRITICAL,
}
# categories whose approvals must carry written justification + evidence references
EVIDENCE_REQUIRED = {"budget_change", "external_api_activation", "external_data_transfer",
                     "external_communication"}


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
    SOFTWARE_LICENSES = "software_licenses"
    AI_SERVICES = "ai_services"
    CONTRACTORS = "contractors"
    ART_ANIMATION = "art_animation"
    AUDIO = "audio"
    HARDWARE = "hardware"
    MARKETING = "marketing"
    TESTING = "testing"
    PUBLISHING = "publishing"
    INFRASTRUCTURE = "infrastructure"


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


class AgentState(str, Enum):
    REGISTERED = "registered"
    READY = "ready"
    BUSY = "busy"
    PAUSED = "paused"
    DISABLED = "disabled"
    ERROR = "error"


class ProviderStatus(str, Enum):
    AVAILABLE = "AVAILABLE"
    DISABLED = "DISABLED"
    NOT_CONFIGURED = "NOT_CONFIGURED"
    ERROR = "ERROR"


class VerificationStatus(str, Enum):
    UNVERIFIED = "unverified"
    AGENT_GENERATED = "agent_generated"
    HUMAN_REVIEWED = "human_reviewed"
    HUMAN_VERIFIED = "human_verified"
    SUPERSEDED = "superseded"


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
    approved_budget: Optional[float] = None             # major units, derived from approved_budget_minor (display only)
    approved_budget_minor: Optional[int] = None
    unity_path: Optional[str] = None
    is_demo: bool = False
    created_at: str = ""
    genre: str = ""
    platform: str = "PC (Steam)"
    engine: str = "Unity 2022.3 LTS"
    production_stage: str = "research"
    execution_mode: str = "supervised"
    access_mode: str = "open"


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
    archived_at: Optional[str] = None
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
    max_amount: Optional[float] = None                  # major units, derived from max_amount_minor (display only)
    max_amount_minor: Optional[int] = None              # authoritative: exact integer minor units
    currency: Optional[str] = None
    revoked_at: Optional[str] = None
    revoked_by: Optional[str] = None
    revocation_reason: str = ""
    risk: RiskLevel = RiskLevel.MEDIUM
    evidence: list[str] = Field(default_factory=list)
    required_permission: str = "approve_requests"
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
    amount: float = Field(ge=0)                         # major units, derived from amount_minor (display only)
    amount_minor: int = Field(default=0, ge=0)
    currency: str = "USD"
    reference: Optional[str] = None
    recorded_by: str = ""
    description: str = ""
    approval_id: Optional[int] = None
    reservation_id: Optional[int] = None
    created_at: str = ""


class BudgetReservation(BaseModel):
    id: int
    project_id: int
    category: BudgetCategory
    amount: float
    amount_minor: int = 0
    currency: str
    status: str = "active"
    reference: str = ""
    approval_id: Optional[int] = None
    reserved_by: str = ""
    note: str = ""
    created_at: str = ""
    closed_at: Optional[str] = None
    closed_by: Optional[str] = None


class BudgetSummary(BaseModel):
    project_id: int
    currency: Optional[str] = None
    approved: Optional[float] = None
    reserved: float = 0.0
    available: Optional[float] = None
    allocated: float = 0.0                 # sum of category limits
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
    project_id: Optional[int] = None
    result: str = "success"
    actor_verified: bool = False
    details: dict[str, Any] = Field(default_factory=dict)
    uid: str = ""
    correlation_id: str = ""
    prev_hash: str = ""
    row_hash: str = ""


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
    verification_status: VerificationStatus = VerificationStatus.UNVERIFIED
    superseded_by: Optional[int] = None
    expires_at: Optional[str] = None
    review_after: Optional[str] = None
    related_tasks: list[int] = Field(default_factory=list)
    related_deliverables: list[str] = Field(default_factory=list)
    provenance: dict[str, Any] = Field(default_factory=dict)
    created_at: str = ""
    updated_at: str = ""


class MemoryConflict(BaseModel):
    id: int
    scope: str
    project_id: Optional[int] = None
    agent_id: Optional[str] = None
    entry_a: int
    entry_b: int
    kind: str = "content_mismatch"
    description: str = ""
    status: str = "open"
    detected_at: str = ""
    resolved_by: Optional[str] = None
    resolution: str = ""
    resolved_at: Optional[str] = None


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
    parameters: dict[str, Any] = Field(default_factory=dict)
    workflow_version: str = ""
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
    project_id: Optional[int] = None
    prompt_version: str = ""
    output_ref: str = ""
    context: dict[str, Any] = Field(default_factory=dict)
    validation: dict[str, Any] = Field(default_factory=dict)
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


class AgentRecord(BaseModel):
    id: str
    name: str
    department: str = ""
    version: str = ""
    lifecycle_state: AgentState
    status: AgentStatus
    health: str = "unknown"
    last_error: str = ""
    updated_at: str = ""


class AgentLifecycleEvent(BaseModel):
    id: int
    agent_id: str
    from_state: Optional[str] = None
    to_state: str
    actor: str
    reason: str = ""
    at: str


class AgentMessage(BaseModel):
    id: int
    uid: str = ""
    correlation_id: str
    kind: str
    from_agent: str
    to_agent: str
    project_id: Optional[int] = None
    task_id: Optional[int] = None
    subject: str = ""
    body: str = ""
    context_refs: list[str] = Field(default_factory=list)
    deliverable_refs: list[str] = Field(default_factory=list)
    in_reply_to: Optional[int] = None
    created_task_id: Optional[int] = None
    created_at: str = ""


class TaskComment(BaseModel):
    id: int
    task_id: int
    author: str
    author_type: str
    body: str
    created_at: str


class TaskDeliverable(BaseModel):
    id: int
    task_id: int
    name: str
    ref: str
    kind: str = "document"
    added_by: str
    created_at: str


class SchedulerDecision(BaseModel):
    id: int
    at: str
    project_id: Optional[int] = None
    task_id: Optional[int] = None
    decision: str
    reason: str = ""
    actor: str = ""
