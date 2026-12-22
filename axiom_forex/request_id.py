"""Validation for opaque LIVE request identifiers.

Request ids are durable correlation keys and are also used to derive bounded
MT5 comments.  Keep the existing ASCII colon/underscore/hyphen forms used by
AXIOM, but do not allow values that the audit sanitizer would rewrite (paths,
URLs, whitespace, or account-like numbers).
"""

from __future__ import annotations

import re

_REQUEST_ID = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_ACCOUNT_NUMBER = re.compile(r"(?<![A-Za-z0-9])\d{5,}(?![A-Za-z0-9])")


def is_safe_request_id(value: object) -> bool:
    """Return whether *value* is a stable, sanitizer-preserving opaque id."""

    if not isinstance(value, str) or _REQUEST_ID.fullmatch(value) is None:
        return False
    return _ACCOUNT_NUMBER.search(value) is None


__all__ = ["is_safe_request_id"]
