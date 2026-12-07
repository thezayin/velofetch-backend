class DomainError(Exception):
    """Base exception for all domain-level errors."""


class UnsafeUrlError(DomainError):
    """Raised when a URL fails SSRF or scheme validation."""


class BlockedDomainError(DomainError):
    """Raised when a URL or domain is on the DMCA blocklist."""


class ExtractionError(DomainError):
    """Raised when media metadata or streams cannot be extracted."""


class JobNotFoundError(DomainError):
    """Raised when a requested download job does not exist."""
