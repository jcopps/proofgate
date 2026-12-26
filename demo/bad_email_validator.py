"""Intentionally flawed email validator example for the proofgate demo."""

from __future__ import annotations


def is_valid_email(email: str) -> bool:
    """Buggy validator: only checks for the presence of '@'."""
    return "@" in email
