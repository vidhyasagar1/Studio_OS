"""Trusted identity and authorization boundary.

Model (implemented, local-development grade - see docs/SECURITY.md for limits):

* Authority comes from a **Principal object**, never from a name string.
* HUMAN principals are issued only by `IdentityService.authenticate()` after a passphrase check
  against a configured **operator** (scrypt-hashed in the database).
* AGENT / SYSTEM principals are issued by trusted infrastructure (`issue_agent`, `issue_system`)
  and carry NO operator permissions, ever.
* Every principal is HMAC-signed with a per-process secret. Services re-verify the signature,
  expiry, session revocation and the operator's CURRENT role in the database on every governed call,
  so a forged, edited, expired, stale or deactivated principal is refused.
* A plain `str` actor is only an unverified audit label; it can never satisfy a governed operation.

Honest limit: this protects against caller-supplied identities (LLM/tool/dashboard input), not against
malicious Python code running inside the same process (it could read the signing key). Process
isolation / OS-level identity is a Phase 2 item.
"""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum
from typing import Callable, Optional, Union

from pydantic import BaseModel

from .database import transaction, utcnow
from .exceptions import AuthenticationError, NotFoundError, PermissionDenied, ValidationFailed


class PrincipalType(str, Enum):
    HUMAN = "human"
    AGENT = "agent"
    SYSTEM = "system"


class Permission(str, Enum):
    """Operator (human) permissions. Distinct from the capability vocabulary in core/permissions.py."""
    OPERATE = "operate"
    REVIEW_TASKS = "review_tasks"
    ATTEST_AI = "attest_ai"
    VERIFY_RESULTS = "verify_results"
    VERIFY_MEMORY = "verify_memory"
    WRITE_STUDIO_MEMORY = "write_studio_memory"
    APPROVE_REQUESTS = "approve_requests"
    APPROVE_BUDGET = "approve_budget"
    RECORD_EXPENDITURE = "record_expenditure"
    CHANGE_GOVERNANCE = "change_governance"
    MANAGE_OPERATORS = "manage_operators"


ROLE_PERMISSIONS: dict[str, frozenset[str]] = {
    "owner": frozenset(p.value for p in Permission),
    "approver": frozenset({"operate", "review_tasks", "attest_ai", "verify_results", "verify_memory",
                           "write_studio_memory", "approve_requests", "approve_budget",
                           "record_expenditure"}),
    "operator": frozenset({"operate", "review_tasks", "attest_ai", "verify_results"}),
    "viewer": frozenset(),
}
ROLES = tuple(ROLE_PERMISSIONS)

_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9 ._-]{1,39}$")
# Any WORD of an operator name may not be one of these (blocks 'claude-code', 'agent_007', 'CEO Agent', ...).
_RESERVED_WORDS = {"agent", "system", "bot", "claude", "anthropic", "assistant", "copilot", "gpt", "llm", "model",
                   "workflow", "scheduler", "automation", "service", "root", "admin", "administrator",
                   "unknown", "human"}
MIN_PASSPHRASE = 12
MAX_ATTEMPTS = 5
LOCK_MINUTES = 15
_SCRYPT = dict(n=2 ** 14, r=8, p=1, dklen=32, maxmem=64 * 1024 * 1024)
AGENT_TOKEN_MINUTES = 60


@dataclass(frozen=True)
class Principal:
    """A signed identity. Construct only via IdentityService; hand-built instances fail verification."""
    id: str
    type: PrincipalType
    role: str
    session_id: str
    issued_at: str
    expires_at: str
    tag: str

    def __repr__(self) -> str:  # never print the signature
        return f"Principal({self.type.value}:{self.id})"

    @property
    def is_human(self) -> bool:
        return self.type is PrincipalType.HUMAN


Actor = Union[str, Principal]


def actor_name(actor: Actor) -> str:
    """Display/attribution name. A str is an UNVERIFIED label."""
    return actor.id if isinstance(actor, Principal) else str(actor)


class Operator(BaseModel):
    id: int
    name: str
    role: str
    active: bool
    created_by: str = ""
    created_at: str = ""
    last_login: Optional[str] = None


class IdentityService:
    def __init__(self, conn: sqlite3.Connection, audit=None, clock: Callable[[], datetime] = utcnow,
                 session_ttl_minutes: int = 480, key: Optional[bytes] = None):
        self.conn, self.audit, self.clock = conn, audit, clock
        self.session_ttl_minutes = session_ttl_minutes
        self._key = key or secrets.token_bytes(32)      # per-process; sessions end on restart
        self._revoked: set[str] = set()
        self.policy = None            # PolicyManager, injected by the orchestrator (operator administration decisions)

    # ------------------------------------------------------------ internals
    def _now(self) -> str:
        return self.clock().isoformat(timespec="seconds")

    def _sign(self, id_: str, type_: PrincipalType, role: str, session: str, issued: str, expires: str) -> str:
        msg = "|".join([id_, type_.value, role, session, issued, expires]).encode("utf-8")
        return hmac.new(self._key, msg, hashlib.sha256).hexdigest()

    def _issue(self, id_: str, type_: PrincipalType, role: str, ttl_minutes: int) -> Principal:
        issued = self._now()
        expires = (self.clock() + timedelta(minutes=ttl_minutes)).isoformat(timespec="seconds")
        session = secrets.token_hex(16)
        return Principal(id_, type_, role, session, issued, expires,
                         self._sign(id_, type_, role, session, issued, expires))

    @staticmethod
    def _hash(passphrase: str, salt: bytes) -> bytes:
        return hashlib.scrypt(passphrase.encode("utf-8"), salt=salt, **_SCRYPT)

    def _log(self, actor, action: str, entity_id: str = "", **details) -> None:
        if self.audit:
            denied = action in ("auth.failed", "auth.locked_out", "auth.denied")
            self.audit.log(actor, action, "operator", entity_id, category="security", details=details,
                           result="denied" if denied else "success")

    # ------------------------------------------------------------ operators
    def _admin(self, by: object, key: str) -> Principal:
        """Operator-administration gate: the central studio action when a policy engine is wired, else the bare permission check."""
        if self.policy is not None:
            return self.policy.authorize_studio(key, by)
        return self.require_human(by, Permission.MANAGE_OPERATORS)

    def _verify_audited(self, by: object, key: str) -> Principal:
        """Verify a caller whose permission is decided later (self-service reads); a refused unauthenticated attempt is audited
        under the same policy key as any other denial."""
        try:
            return self.verify(by)
        except AuthenticationError as e:
            if self.policy is not None:
                self.policy._record(key, by if isinstance(by, (str, Principal)) else "unknown", None, "", "denied", key, str(e))
            raise

    def operator_count(self) -> int:
        return self.conn.execute("SELECT COUNT(*) FROM operators WHERE active=1").fetchone()[0]

    @staticmethod
    def validate_name(name: str) -> str:
        name = (name or "").strip()
        if not _NAME_RE.match(name):
            raise ValidationFailed("operator name must be 2-40 chars: letters, digits, space, . _ - (start with a letter)")
        words = [w for w in re.split(r"[\s._-]+", name.lower()) if w]
        if any(w in _RESERVED_WORDS or w.rstrip("0123456789") in _RESERVED_WORDS for w in words):
            raise ValidationFailed(f"operator name '{name}' is reserved and could impersonate a non-human identity")
        return name

    @staticmethod
    def validate_passphrase(passphrase: str) -> None:
        if not isinstance(passphrase, str) or len(passphrase) < MIN_PASSPHRASE or len(set(passphrase)) < 6:
            raise ValidationFailed(f"passphrase must be at least {MIN_PASSPHRASE} characters with some variety")

    def create_operator(self, name: str, role: str, passphrase: str,
                        created_by: Optional[Principal] = None) -> Operator:
        """First operator (bootstrap, must be 'owner', local CLI only); afterwards needs MANAGE_OPERATORS."""
        name = self.validate_name(name)
        if role not in ROLES:
            raise ValidationFailed(f"role must be one of {ROLES}")
        self.validate_passphrase(passphrase)
        if self.operator_count() == 0:
            if role != "owner":
                raise ValidationFailed("the first operator must have the 'owner' role")
            creator = "bootstrap:local-cli"
        else:
            creator = self._admin(created_by, "operator.create").id
        salt = secrets.token_bytes(16)
        with transaction(self.conn):
            try:
                cur = self.conn.execute(
                    "INSERT INTO operators (name,role,kdf,salt,pw_hash,created_by,created_at) VALUES (?,?,?,?,?,?,?)",
                    (name, role, "scrypt-n16384-r8-p1", salt, self._hash(passphrase, salt), creator, self._now()))
            except sqlite3.IntegrityError:
                raise ValidationFailed(f"operator '{name}' already exists") from None
            self._log(creator, "operator.created", name, role=role)
        return self._operator(cur.lastrowid)

    def _operator(self, op_id: int) -> Operator:
        r = self.conn.execute("SELECT * FROM operators WHERE id=?", (op_id,)).fetchone()
        d = dict(r)
        d["active"] = bool(d["active"])
        return Operator(**d)

    def list_operators(self) -> list[Operator]:
        return [self._operator(r[0]) for r in self.conn.execute("SELECT id FROM operators ORDER BY id")]

    def _owners_left_after(self, name: str) -> int:
        return self.conn.execute(
            "SELECT COUNT(*) FROM operators WHERE active=1 AND role='owner' AND LOWER(name)<>LOWER(?)", (name,)
        ).fetchone()[0]

    def deactivate_operator(self, name: str, by: Principal) -> Operator:
        actor = self._admin(by, "operator.deactivate")
        row = self.conn.execute("SELECT id, role FROM operators WHERE name=? AND active=1", (name,)).fetchone()
        if row is None:
            raise NotFoundError(f"active operator '{name}' not found")
        if row["role"] == "owner" and self._owners_left_after(name) == 0:
            raise ValidationFailed("cannot deactivate the last active owner")
        if (name or "").lower() == actor.id.lower():
            raise ValidationFailed("you cannot deactivate your own account; ask another owner")
        with transaction(self.conn):
            self.conn.execute("UPDATE operators SET active=0 WHERE id=?", (row["id"],))
            self.conn.execute("UPDATE operator_sessions SET revoked_at=?, revoked_by=?, revoke_reason='operator deactivated' "
                              "WHERE LOWER(operator)=LOWER(?) AND revoked_at IS NULL", (self._now(), actor.id, name))
            self._log(actor, "operator.deactivated", name)
        return self._operator(row["id"])

    def set_role(self, name: str, role: str, by: Principal) -> Operator:
        actor = self._admin(by, "operator.set_role")
        if role not in ROLES:
            raise ValidationFailed(f"role must be one of {ROLES}")
        row = self.conn.execute("SELECT id, role FROM operators WHERE name=? AND active=1", (name,)).fetchone()
        if row is None:
            raise NotFoundError(f"active operator '{name}' not found")
        if row["role"] == "owner" and role != "owner" and self._owners_left_after(name) == 0:
            raise ValidationFailed("cannot demote the last active owner")
        if (name or "").lower() == actor.id.lower():
            raise ValidationFailed("you cannot change your own role")
        with transaction(self.conn):
            self.conn.execute("UPDATE operators SET role=? WHERE id=?", (role, row["id"]))
            self._log(actor, "operator.role_changed", name, from_role=row["role"], to_role=role)
        return self._operator(row["id"])

    # --------------------------------------------------------- authentication
    def authenticate(self, name: str, passphrase: str) -> Principal:
        """Verify operator credentials and issue a HUMAN principal. Generic errors (no user enumeration)."""
        generic = AuthenticationError("invalid operator name or passphrase")
        row = self.conn.execute("SELECT * FROM operators WHERE name=?", ((name or "").strip(),)).fetchone()
        if row is None or not row["active"]:
            self._hash(passphrase or "", b"\x00" * 16)       # equalize timing
            self._log("unknown", "auth.failed", "", reason="unknown or inactive operator")
            raise generic
        if row["locked_until"] and row["locked_until"] > self._now():
            self._log(row["name"], "auth.locked_out", row["name"])
            raise AuthenticationError("operator is temporarily locked after repeated failures")
        ok = hmac.compare_digest(self._hash(passphrase or "", bytes(row["salt"])), bytes(row["pw_hash"]))
        if not ok:
            attempts = row["failed_attempts"] + 1
            locked = (self.clock() + timedelta(minutes=LOCK_MINUTES)).isoformat(timespec="seconds") \
                if attempts >= MAX_ATTEMPTS else None
            with transaction(self.conn):
                self.conn.execute("UPDATE operators SET failed_attempts=?, locked_until=? WHERE id=?",
                                  (0 if locked else attempts, locked, row["id"]))
                self._log(row["name"], "auth.failed", row["name"], attempts=attempts, locked=bool(locked))
            raise generic
        with transaction(self.conn):
            self.conn.execute("UPDATE operators SET failed_attempts=0, locked_until=NULL, last_login=? WHERE id=?",
                              (self._now(), row["id"]))
        p = self._issue(row["name"], PrincipalType.HUMAN, row["role"], self.session_ttl_minutes)
        self._record_session(p)
        self._log(p, "auth.succeeded", row["name"], role=row["role"])
        return p

    def issue_agent(self, agent_id: str) -> Principal:
        """For TRUSTED infrastructure only (orchestrator / execution adapter). Holds no operator permissions."""
        if not re.fullmatch(r"[a-z][a-z0-9_]{1,63}", agent_id or ""):
            raise ValidationFailed("invalid agent id")
        return self._issue(f"agent:{agent_id}", PrincipalType.AGENT, "agent", AGENT_TOKEN_MINUTES)

    def issue_system(self, component: str) -> Principal:
        if not re.fullmatch(r"[a-z][a-z0-9_]{1,63}", component or ""):
            raise ValidationFailed("invalid component name")
        return self._issue(f"system:{component}", PrincipalType.SYSTEM, "system", AGENT_TOKEN_MINUTES)

    def revoke_session(self, principal: Principal, reason: str = "sign-out", by: Optional[str] = None) -> None:
        if isinstance(principal, Principal):
            self._revoked.add(principal.session_id)
            if principal.type is PrincipalType.HUMAN:
                with transaction(self.conn):
                    self.conn.execute("UPDATE operator_sessions SET revoked_at=?, revoked_by=?, revoke_reason=? "
                                      "WHERE session_id=? AND revoked_at IS NULL",
                                      (self._now(), by or principal.id, reason, principal.session_id))
                self._log(principal.id, "auth.signed_out", principal.id, reason=reason)

    def _record_session(self, p: Principal) -> None:
        with transaction(self.conn):
            self.conn.execute("INSERT INTO operator_sessions (session_id,operator,role,issued_at,expires_at) VALUES (?,?,?,?,?)",
                              (p.session_id, p.id, p.role, p.issued_at, p.expires_at))

    def _session_revoked(self, session_id: str) -> bool:
        r = self.conn.execute("SELECT revoked_at FROM operator_sessions WHERE session_id=?", (session_id,)).fetchone()
        return bool(r and r[0])

    def active_sessions(self, by: Principal, operator: Optional[str] = None) -> list[dict]:
        """Sessions that are neither revoked nor expired. Needs manage_operators (an operator may list their own)."""
        p = self._verify_audited(by, "operator.sessions")
        if operator is None or operator.lower() != p.id.lower():
            self._admin(p, "operator.sessions")
        q, a = ("SELECT session_id, operator, role, issued_at, expires_at FROM operator_sessions "
                "WHERE revoked_at IS NULL AND expires_at > ?"), [self._now()]
        if operator is not None:
            q, a = q + " AND LOWER(operator)=LOWER(?)", [*a, operator]
        return [dict(r) | {"session_id": r["session_id"][:8] + "..."} for r in self.conn.execute(q + " ORDER BY issued_at DESC", a)
                if r["session_id"] not in self._revoked]

    def revoke_operator_sessions(self, name: str, by: Principal, reason: str) -> int:
        actor = self._admin(by, "operator.revoke_sessions")
        if not reason or not reason.strip():
            raise ValidationFailed("a reason is required to revoke sessions")
        ids = [r[0] for r in self.conn.execute(
            "SELECT session_id FROM operator_sessions WHERE LOWER(operator)=LOWER(?) AND revoked_at IS NULL", (name,))]
        with transaction(self.conn):
            self.conn.execute("UPDATE operator_sessions SET revoked_at=?, revoked_by=?, revoke_reason=? "
                              "WHERE LOWER(operator)=LOWER(?) AND revoked_at IS NULL", (self._now(), actor.id, reason.strip(), name))
        self._revoked.update(ids)
        self._log(actor, "operator.sessions_revoked", name, count=len(ids), reason=reason.strip())
        return len(ids)

    def reactivate_operator(self, name: str, by: Principal) -> Operator:
        actor = self._admin(by, "operator.reactivate")
        row = self.conn.execute("SELECT id FROM operators WHERE name=? AND active=0", (name,)).fetchone()
        if row is None:
            raise NotFoundError(f"inactive operator '{name}' not found")
        with transaction(self.conn):
            self.conn.execute("UPDATE operators SET active=1, failed_attempts=0, locked_until=NULL WHERE id=?", (row["id"],))
            self._log(actor, "operator.reactivated", name)
        return self._operator(row["id"])

    def describe_operator(self, name: str, by: Principal) -> dict:
        """Permission inspector: role, status, effective permissions, project memberships, security state. manage_operators, or
        the operator themself."""
        p = self._verify_audited(by, "operator.inspect")
        if p.id.lower() != (name or "").lower():
            self._admin(p, "operator.inspect")
        row = self.conn.execute("SELECT * FROM operators WHERE LOWER(name)=LOWER(?)", (name,)).fetchone()
        if row is None:
            raise NotFoundError(f"operator '{name}' not found")
        members = [dict(r) for r in self.conn.execute(
            "SELECT project_id, role FROM project_members WHERE LOWER(operator)=LOWER(?) ORDER BY project_id", (row["name"],))]
        active = self.conn.execute("SELECT COUNT(*) FROM operator_sessions WHERE LOWER(operator)=LOWER(?) AND revoked_at IS NULL "
                                   "AND expires_at > ?", (row["name"], self._now())).fetchone()[0]
        return {"name": row["name"], "role": row["role"], "active": bool(row["active"]),
                "permissions": sorted(ROLE_PERMISSIONS[row["role"]]), "projects": members, "last_login": row["last_login"],
                "failed_attempts": row["failed_attempts"], "locked_until": row["locked_until"],
                "created_by": row["created_by"], "created_at": row["created_at"], "active_sessions": active}

    # ------------------------------------------------------------ verification
    def verify(self, principal: object) -> Principal:
        """Raise AuthenticationError unless `principal` is a genuine, current, issued principal."""
        if not isinstance(principal, Principal):
            raise AuthenticationError("a verified principal is required; a name string is not proof of identity")
        expect = self._sign(principal.id, principal.type, principal.role, principal.session_id,
                            principal.issued_at, principal.expires_at)
        if not hmac.compare_digest(expect, principal.tag):
            raise AuthenticationError("principal failed signature verification (forged or altered)")
        if principal.expires_at < self._now():
            raise AuthenticationError("session expired; sign in again")
        if principal.session_id in self._revoked or (principal.type is PrincipalType.HUMAN
                                                     and self._session_revoked(principal.session_id)):
            raise AuthenticationError("session was signed out")
        if principal.type is PrincipalType.HUMAN:
            row = self.conn.execute("SELECT role, active FROM operators WHERE LOWER(name)=LOWER(?)",
                                    (principal.id,)).fetchone()
            if row is None or not row["active"] or row["role"] != principal.role:
                raise AuthenticationError("operator is no longer active or their role changed; sign in again")
        return principal

    def is_valid(self, principal: object) -> bool:
        try:
            self.verify(principal)
            return True
        except AuthenticationError:
            return False

    def permissions_of(self, principal: Principal) -> frozenset[str]:
        self.verify(principal)
        if principal.type is not PrincipalType.HUMAN:
            return frozenset()
        row = self.conn.execute("SELECT role FROM operators WHERE LOWER(name)=LOWER(?)", (principal.id,)).fetchone()
        return ROLE_PERMISSIONS[row["role"]]

    def require_human(self, principal: object, permission: Permission) -> Principal:
        """The single gate for every human-only action."""
        p = self.verify(principal)
        if p.type is not PrincipalType.HUMAN:
            self._log(p, "auth.denied", "", permission=permission.value, reason="non-human principal")
            raise PermissionDenied(f"'{permission.value}' requires a verified human; {p.type.value} principals can never do this")
        if permission.value not in ROLE_PERMISSIONS[p.role]:
            self._log(p, "auth.denied", "", permission=permission.value, reason="role lacks permission")
            raise PermissionDenied(f"role '{p.role}' lacks permission '{permission.value}'")
        return p

    def require_agent(self, principal: object) -> str:
        """Return the agent id of a verified AGENT principal."""
        p = self.verify(principal)
        if p.type is not PrincipalType.AGENT:
            raise PermissionDenied("an agent principal is required")
        return p.id.split(":", 1)[1]
