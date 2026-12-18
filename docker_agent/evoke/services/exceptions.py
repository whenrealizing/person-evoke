from __future__ import annotations


class DomainValidationError(ValueError):
    """Raised when domain input validation fails (maps to HTTP 400)."""


class DomainNotFoundError(LookupError):
    """Raised when a requested entity does not exist (maps to HTTP 404)."""
