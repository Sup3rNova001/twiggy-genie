class DomainError(Exception):
    """A business-rule failure. `code` is stable and machine readable; `message` is for humans and LLMs."""

    status_code = 400

    def __init__(self, code: str, message: str, details: dict | None = None, status_code: int | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}
        if status_code:
            self.status_code = status_code

    def to_dict(self) -> dict:
        return {"ok": False, "error": {"code": self.code, "message": self.message, **self.details}}


class NotFound(DomainError):
    status_code = 404


class GuardrailViolation(DomainError):
    status_code = 422


class Conflict(DomainError):
    status_code = 409
