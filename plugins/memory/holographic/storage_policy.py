"""Central storage policy for atomic Holographic memory facts.

This module deliberately owns only representation-independent storage bounds.
Secret detection, capture eligibility, provenance, and namespace authorization
remain with their existing callers.
"""

from __future__ import annotations

MAX_ATOMIC_FACT_CHARS = 8_192
MAX_ATOMIC_FACT_UTF8_BYTES = 32_768


class AtomicFactValidationError(ValueError):
    """Raised when content cannot be stored as one atomic fact."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


def validate_atomic_fact(content: str, *, field_name: str = "content") -> str:
    """Return stripped fact content after enforcing the atomic storage bounds.

    The value is never shortened. Invalid or oversized content is rejected with
    a stable reason code on :class:`AtomicFactValidationError`.
    """
    if not isinstance(content, str):
        raise AtomicFactValidationError(
            "invalid_type",
            f"{field_name} must be a string",
        )

    value = content.strip()
    if not value:
        raise AtomicFactValidationError(
            "empty",
            f"{field_name} must not be empty",
        )

    try:
        byte_count = len(value.encode("utf-8"))
    except UnicodeEncodeError as exc:
        raise AtomicFactValidationError(
            "invalid_utf8",
            f"{field_name} is not valid UTF-8 text",
        ) from exc
    if byte_count > MAX_ATOMIC_FACT_UTF8_BYTES:
        raise AtomicFactValidationError(
            "too_many_utf8_bytes",
            f"{field_name} exceeds the atomic fact limit: {byte_count} UTF-8 bytes > {MAX_ATOMIC_FACT_UTF8_BYTES}",
        )

    char_count = len(value)
    if char_count > MAX_ATOMIC_FACT_CHARS:
        raise AtomicFactValidationError(
            "too_many_characters",
            f"{field_name} exceeds the atomic fact limit: {char_count} characters > {MAX_ATOMIC_FACT_CHARS}",
        )

    return value


def atomic_fact_problem(content: str, *, field_name: str = "content") -> str | None:
    """Return the storage-policy error message for ``content``, if any."""
    try:
        validate_atomic_fact(content, field_name=field_name)
    except AtomicFactValidationError as exc:
        return str(exc)
    return None
