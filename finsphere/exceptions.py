"""
FinSphere AI - Domain Exceptions
"""


class FinSphereError(Exception):
    """Base exception for FinSphere domain errors."""


class InsufficientFunds(FinSphereError):
    """Raised when a debit would cause an account balance to go below zero."""


class InvalidApprovalState(FinSphereError):
    """Raised when trying to review an approval that is not in 'pending' state."""


class InvalidStateTransition(FinSphereError):
    """Raised when an illegal payment/transaction state transition is attempted."""


class DatabaseConnectionError(FinSphereError):
    """Raised when the configured database is missing or unreachable."""


class PermissionDenied(PermissionError):
    """Raised when an actor lacks role or account ownership permissions."""
