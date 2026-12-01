"""Roles known to SEGB."""

from __future__ import annotations

from enum import Enum


class Role(str, Enum):
    AUDITOR = "auditor"
    LOGGER = "logger"
    ADMIN = "admin"


ROLE_VALUES = frozenset(role.value for role in Role)
