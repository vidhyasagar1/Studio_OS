"""Central governance policy: which actions are gated, protected branches, git classification."""
from __future__ import annotations

from typing import Optional

from ..core.models import ActionCategory

PROTECTED_BRANCHES = frozenset({"main", "master", "production"})

POLICY_TABLE = {
    ActionCategory.PURCHASE: "Buying assets, licenses, tools or services",
    ActionCategory.PAID_SUBSCRIPTION: "Starting or renewing a paid subscription or metered API usage",
    ActionCategory.EXTERNAL_PUBLISH: "Publishing anything outside the studio (store page, social, press)",
    ActionCategory.DESTRUCTIVE_OP: "Deleting or irreversibly changing data or files",
    ActionCategory.PRODUCTION_RELEASE: "Shipping a production release",
    ActionCategory.PROTECTED_GIT_OPERATION: "Changing a protected Git branch",
}

_GIT_READ_ONLY = frozenset({"status", "log", "diff", "show", "rev-parse", "ls-files", "describe",
                            "blame", "shortlog", "ls-remote", "remote", "config", "fetch"})
_GIT_MUTATING = frozenset({"commit", "merge", "rebase", "reset", "push", "tag", "cherry-pick",
                           "revert", "pull", "checkout", "switch", "am", "apply", "stash"})
_GIT_DESTRUCTIVE_FLAGS = {"--force", "-f", "--force-with-lease", "--hard", "-D", "--delete", "-d"}


class PolicyManager:
    def __init__(self, approvals):
        self.approvals = approvals

    @staticmethod
    def is_protected_branch(branch: str) -> bool:
        b = (branch or "").strip().lower()
        return b in PROTECTED_BRANCHES or b.startswith("release/") or b.startswith("release-")

    def gate(self, category: ActionCategory, approval_id: Optional[int]):
        """Raise ApprovalRequired unless a valid human approval for `category` is supplied."""
        return self.approvals.consume(approval_id, category)

    def required_for_git(self, args: list[str], current_branch: str) -> set[ActionCategory]:
        """Categories of human approval needed for a git invocation (unknown commands: deny by default)."""
        if not args:
            return {ActionCategory.DESTRUCTIVE_OP}
        sub, rest = args[0], args[1:]
        needed: set[ActionCategory] = set()
        flags = {a for a in rest if a.startswith("-")}
        if sub == "branch":
            if flags & {"-D", "-d", "--delete", "-m", "-M"}:
                needed.add(ActionCategory.DESTRUCTIVE_OP)
            return needed
        if sub in _GIT_READ_ONLY:
            if sub == "config" and flags & {"--global", "--system", "--unset", "--add"}:
                needed.add(ActionCategory.DESTRUCTIVE_OP)
            return needed
        if sub not in _GIT_MUTATING and sub not in {"clean", "rm", "gc", "prune", "filter-branch"}:
            return {ActionCategory.DESTRUCTIVE_OP}
        if sub in {"clean", "rm", "gc", "prune", "filter-branch"} or flags & _GIT_DESTRUCTIVE_FLAGS:
            needed.add(ActionCategory.DESTRUCTIVE_OP)
        targets = {t.split(":")[-1].strip().lower() for t in rest if not t.startswith("-")}
        if self.is_protected_branch(current_branch) or any(self.is_protected_branch(t) for t in targets):
            if sub != "stash":
                needed.add(ActionCategory.PROTECTED_GIT_OPERATION)
        return needed

    def check_git(self, args: list[str], current_branch: str,
                  approval_ids: Optional[dict[ActionCategory, int]] = None) -> None:
        """Consume the approvals a git operation needs; raises ApprovalRequired if any is missing."""
        approval_ids = approval_ids or {}
        needed = self.required_for_git(args, current_branch)
        for cat in sorted(needed, key=lambda c: c.value):
            self.approvals.consume(approval_ids.get(cat), cat)
