"""Public errors with safe messages; raw SQL and private content stay out of logs."""


class SteallerError(Exception):
    """Base error for callers to handle."""


class StorageError(SteallerError):
    """A database operation failed and its transaction was rolled back."""


class ContentIntegrityError(StorageError):
    """Stored text failed decompression, byte-length, or SHA-256 verification."""


class SchemaVersionError(SteallerError):
    """The database needs an explicit migration or is not a STEALLER database."""


class NotFoundError(SteallerError):
    """The requested source or document does not exist."""


class ConflictError(SteallerError):
    """The requested operation conflicts with the current resource state."""

    def __init__(self, message: str = "", *, code: str = "conflict") -> None:
        super().__init__(message)
        self.code = code


class DuplicateSourceError(SteallerError):
    def __init__(self, existing_source_id: str) -> None:
        self.existing_source_id = existing_source_id
        super().__init__(f"Source already registered as {existing_source_id}.")


class InvalidTransitionError(SteallerError):
    """A lifecycle transition is invalid for the current source status."""
