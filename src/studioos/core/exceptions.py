"""Structured application exceptions."""


class StudioOSError(Exception):
    """Base class for all StudioOS errors."""


class NotFoundError(StudioOSError):
    pass


class ValidationFailed(StudioOSError):
    pass


class ConflictError(StudioOSError):
    """Optimistic-concurrency or content conflict."""


class InvalidTransition(StudioOSError):
    pass


class DependencyCycle(StudioOSError):
    pass


class ApprovalRequired(StudioOSError):
    """A gated action was attempted without a valid, human-granted approval."""


class PermissionDenied(StudioOSError):
    pass


class BudgetError(StudioOSError):
    pass


class WorkflowError(StudioOSError):
    pass


class ProviderError(StudioOSError):
    pass


class ProviderDisabled(ProviderError):
    pass


class ConfigurationError(StudioOSError):
    pass


class AuthenticationError(PermissionDenied):
    """Credentials missing, wrong, locked out, or a principal failed verification."""
