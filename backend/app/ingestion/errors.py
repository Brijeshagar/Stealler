from app.core.errors import SteallerError


class IngestionError(SteallerError):
    """A safe, user-facing failure without response bodies or secret URL parameters."""

    def __init__(self, code: str, message: str, *, unsupported: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.unsupported = unsupported
