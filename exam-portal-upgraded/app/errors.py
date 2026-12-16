"""Domain exceptions.

Services raise these; blueprints translate them into flash messages (web) or
JSON error responses (API). Keeping one exception type with an HTTP status and
a stable machine-readable code means both surfaces behave consistently.
"""


class DomainError(Exception):
    """A business-rule violation that is safe to show to the user."""

    def __init__(self, message: str, code: str = "domain_error", status: int = 400):
        super().__init__(message)
        self.message = message
        self.code = code
        self.status = status


class NotFoundError(DomainError):
    def __init__(self, message: str = "The requested item was not found."):
        super().__init__(message, code="not_found", status=404)


class PermissionDeniedError(DomainError):
    def __init__(self, message: str = "You do not have permission to do that."):
        super().__init__(message, code="permission_denied", status=403)


class ConflictError(DomainError):
    """Scheduling/booking conflicts (overlap, duplicate, full, ...)."""

    def __init__(self, message: str):
        super().__init__(message, code="conflict", status=409)


class InvalidTransitionError(DomainError):
    """Illegal state-machine transition."""

    def __init__(self, entity: str, current: str, target: str):
        super().__init__(
            f"Cannot move {entity} from '{current}' to '{target}'.",
            code="invalid_transition",
            status=409,
        )
        self.entity = entity
        self.current = current
        self.target = target
