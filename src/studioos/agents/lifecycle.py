"""Agent lifecycle: REGISTERED -> READY -> BUSY -> ... with explicit, authority-checked transitions.

Principle: moves that RESTRICT an agent (pause, disable) are open to any actor (fail-safe, still audited);
moves that RESTORE or EXTEND capability need a verified human with `operate`, or - for the BUSY/READY/ERROR
bookkeeping done while executing - the trusted runtime (a verified SYSTEM principal). Agent principals
can never change any agent's state. Every change is recorded in an append-only history.
"""
from __future__ import annotations

import sqlite3
from typing import Optional

from ..core.database import transaction, utcnow_iso
from ..core.exceptions import ConfigurationError, InvalidTransition, NotFoundError, PermissionDenied
from ..core.identity import Actor, Permission, PrincipalType
from ..core.models import AgentLifecycleEvent, AgentRecord, AgentState as A, AgentStatus

TRANSITIONS: dict[A, set[A]] = {
    A.REGISTERED: {A.READY, A.DISABLED},
    A.READY: {A.BUSY, A.PAUSED, A.DISABLED, A.ERROR},
    A.BUSY: {A.READY, A.ERROR, A.PAUSED, A.DISABLED},
    A.PAUSED: {A.READY, A.DISABLED},
    A.DISABLED: {A.READY},
    A.ERROR: {A.READY, A.DISABLED},
}
ACTIVE_STATES = {A.READY, A.BUSY}                    # states in which an agent may be assigned / execute
RESTRICTIVE = {A.PAUSED, A.DISABLED}
RUNTIME_MOVES = {(A.READY, A.BUSY), (A.BUSY, A.READY), (A.BUSY, A.ERROR), (A.READY, A.ERROR)}


def status_for(state: A) -> AgentStatus:
    return AgentStatus.ACTIVE if state in ACTIVE_STATES else AgentStatus.INACTIVE


REGISTRY_PRINCIPAL = "system:registry"      # only the identity service can mint a principal with this id


class LifecycleManager:
    policy = None            # PolicyManager, injected by the orchestrator

    def __init__(self, conn: sqlite3.Connection, audit=None, identity=None):
        self.conn, self.audit, self.identity = conn, audit, identity

    # ------------------------------------------------------------------ reads
    def state(self, agent_id: str) -> A:
        r = self.conn.execute("SELECT lifecycle_state FROM agents WHERE id=?", (agent_id,)).fetchone()
        if r is None:
            raise NotFoundError(f"agent '{agent_id}' not found")
        return A(r[0])

    def record(self, agent_id: str) -> AgentRecord:
        r = self.conn.execute("SELECT * FROM agents WHERE id=?", (agent_id,)).fetchone()
        if r is None:
            raise NotFoundError(f"agent '{agent_id}' not found")
        return AgentRecord(id=r["id"], name=r["name"], department=r["department"], version=r["version"],
                           lifecycle_state=A(r["lifecycle_state"]), status=AgentStatus(r["status"]),
                           health=r["health"], last_error=r["last_error"], updated_at=r["updated_at"])

    def history(self, agent_id: str) -> list[AgentLifecycleEvent]:
        self.state(agent_id)
        return [AgentLifecycleEvent(**dict(r)) for r in self.conn.execute(
            "SELECT * FROM agent_lifecycle_events WHERE agent_id=? ORDER BY id", (agent_id,))]

    # -------------------------------------------------------------- authority
    def _authorize(self, frm: Optional[A], to: A, actor: Actor) -> None:
        if to in RESTRICTIVE:
            return                                           # restricting is always allowed (stopping an agent is open by design)
        if self.policy is not None:                          # central decision: studio action table
            key = "agent.lifecycle.runtime_move" if (frm, to) in RUNTIME_MOVES else "agent.lifecycle.restore"
            self.policy.authorize_studio(key, actor, resource=f"{frm.value if frm else None}->{to.value}")
            return
        if self.identity is None:
            if actor == REGISTRY_PRINCIPAL:                  # bare construction (no identity service): definition loading only
                return
            raise ConfigurationError("LifecycleManager has no IdentityService; capability-restoring moves are disabled")
        p = self.identity.verify(actor)                      # a name string raises AuthenticationError here
        if p.type is PrincipalType.HUMAN:
            self.identity.require_human(p, Permission.OPERATE)
        elif p.type is PrincipalType.SYSTEM:
            if p.id == REGISTRY_PRINCIPAL:
                return                                       # the registry loading a definition (verified id, not a flag)
            if (frm, to) not in RUNTIME_MOVES:
                raise PermissionDenied(f"system principals may only perform runtime moves, not {frm and frm.value} -> {to.value}")
        else:
            raise PermissionDenied("agents cannot change any agent's lifecycle state")

    # ------------------------------------------------------------- transition
    def transition(self, agent_id: str, to: A, actor: Actor, reason: str = "", *,
                   health: Optional[str] = None, error: Optional[str] = None) -> AgentRecord:
        to = A(to)
        frm = self.state(agent_id)
        if to not in TRANSITIONS[frm]:
            raise InvalidTransition(f"agent '{agent_id}': {frm.value} -> {to.value} is not allowed")
        self._authorize(frm, to, actor)
        from ..core.identity import actor_name
        with transaction(self.conn):
            sets, args = ["lifecycle_state=?", "status=?", "updated_at=?"], [to.value, status_for(to).value, utcnow_iso()]
            if health is not None:
                sets.append("health=?")
                args.append(health)
            if error is not None:
                sets.append("last_error=?")
                args.append(error[:500])
            res = self.conn.execute(f"UPDATE agents SET {', '.join(sets)} WHERE id=? AND lifecycle_state=?",
                                    [*args, agent_id, frm.value])      # compare-and-swap: no double claims
            if res.rowcount != 1:
                raise InvalidTransition(f"agent '{agent_id}' changed state concurrently (was {frm.value})")
            self.conn.execute(
                "INSERT INTO agent_lifecycle_events (agent_id,from_state,to_state,actor,reason,at) VALUES (?,?,?,?,?,?)",
                (agent_id, frm.value, to.value, actor_name(actor), reason, utcnow_iso()))
            if self.audit:
                self.audit.log(actor, f"agent.{to.value}", "agent", agent_id, category="agent",
                               details={"from": frm.value, "reason": reason})
        return self.record(agent_id)

    def set_health(self, agent_id: str, health: str, error: str = "") -> None:
        if health not in ("ok", "degraded", "error", "unknown"):
            raise InvalidTransition(f"invalid health value '{health}'")
        self.state(agent_id)
        with transaction(self.conn):
            self.conn.execute("UPDATE agents SET health=?, last_error=?, updated_at=? WHERE id=?",
                              (health, error[:500], utcnow_iso(), agent_id))
