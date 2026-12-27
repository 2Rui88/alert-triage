"""Application error taxonomy shared by domain, application and API layers."""

from __future__ import annotations

from typing import Any


class ApplicationError(Exception):
    """Base class for errors that are safe to map to an API response."""

    code = "INTERNAL_ERROR"
    http_status = 500

    def __init__(self, message: str, *, details: Any = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details


class AuthenticationRequiredError(ApplicationError):
    code = "AUTHENTICATION_REQUIRED"
    http_status = 401


class PermissionDeniedError(ApplicationError):
    code = "PERMISSION_DENIED"
    http_status = 403


class ObjectNotFoundError(ApplicationError):
    code = "NOT_FOUND"
    http_status = 404


class ValidationFailedError(ApplicationError):
    code = "VALIDATION_FAILED"
    http_status = 422


class PayloadTooLargeError(ApplicationError):
    code = "PAYLOAD_TOO_LARGE"
    http_status = 413


class ConflictError(ApplicationError):
    code = "CONFLICT"
    http_status = 409


class RateLimitedError(ApplicationError):
    code = "RATE_LIMITED"
    http_status = 429


class WebhookVerificationError(ApplicationError):
    code = "WEBHOOK_VERIFICATION_FAILED"
    http_status = 401


class UpstreamUnavailableError(ApplicationError):
    code = "UPSTREAM_UNAVAILABLE"
    http_status = 503


class FeatureDisabledError(ApplicationError):
    code = "FEATURE_DISABLED"
    http_status = 503


class ToolAccessDeniedError(PermissionDeniedError):
    code = "TOOL_ACCESS_DENIED"


class ToolResourceMismatchError(PermissionDeniedError):
    code = "TOOL_RESOURCE_MISMATCH"


class ToolRateLimitedError(RateLimitedError):
    code = "TOOL_RATE_LIMITED"


class ModelUnavailableError(UpstreamUnavailableError):
    code = "MODEL_UNAVAILABLE"


class ReportNotFoundError(ObjectNotFoundError):
    code = "REPORT_NOT_AVAILABLE"


class EvidenceNotFoundError(ObjectNotFoundError):
    code = "EVIDENCE_NOT_FOUND"


class WorkflowTransientError(ApplicationError):
    code = "WORKFLOW_TRANSIENT_ERROR"
    http_status = 503
