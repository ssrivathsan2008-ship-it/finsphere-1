"""
FinSphere AI - Profile Authentication & Role Enforcement
Provides salted PBKDF2 4-digit PIN hashing/verification for Parent and Teen
profiles and service-layer authorization guards.
"""

from contextvars import ContextVar
from dataclasses import dataclass
import hashlib
import hmac
import os
import re
from typing import Any, Dict, List, Optional, Tuple

from finsphere.database.db import execute_query, log_audit, transaction

DEFAULT_PARENT_PIN = "1234"
DEFAULT_TEEN_PIN = "0000"


@dataclass(frozen=True)
class AuthContext:
    role: str  # 'parent' or 'teen'
    account_id: str
    display_name: str
    unlocked: bool = False


_ACTIVE_AUTH: ContextVar[Optional[AuthContext]] = ContextVar("finsphere_active_auth", default=None)


def validate_pin_format(pin: str) -> str:
    if not isinstance(pin, str) or not re.fullmatch(r"\d{4}", pin):
        raise ValueError("PIN must be exactly 4 numeric digits")
    return pin


def hash_pin(pin: str, salt: Optional[str] = None) -> Tuple[str, str]:
    """Hash a 4-digit PIN using PBKDF2-HMAC-SHA256 with a 16-byte random salt."""
    clean_pin = validate_pin_format(pin)
    salt_hex = salt or os.urandom(16).hex()
    digest = hashlib.pbkdf2_hmac(
        "sha256",
        clean_pin.encode("utf-8"),
        bytes.fromhex(salt_hex),
        100_000,
    ).hex()
    return digest, salt_hex


def get_profiles() -> List[Dict[str, Any]]:
    return execute_query(
        "SELECT id, account_id, role, display_name, created_at FROM profiles ORDER BY role ASC"
    )


def verify_pin(role: str, pin: str) -> bool:
    """Verify a 4-digit PIN against the stored salted hash for the given role."""
    try:
        clean_pin = validate_pin_format(pin)
    except ValueError:
        return False

    rows = execute_query("SELECT * FROM profiles WHERE role = ?", (role.lower(),))
    if not rows:
        return False
    prof = rows[0]
    candidate_hash, _ = hash_pin(clean_pin, salt=prof["pin_salt"])
    return hmac.compare_digest(candidate_hash, prof["pin_hash"])


def set_active_auth(ctx: Optional[AuthContext]) -> None:
    _ACTIVE_AUTH.set(ctx)


def get_active_auth() -> Optional[AuthContext]:
    return _ACTIVE_AUTH.get()


def switch_profile_locked(role: str) -> AuthContext:
    """Switch active profile in locked state (requires PIN before privileged actions)."""
    rows = execute_query("SELECT * FROM profiles WHERE role = ?", (role.lower(),))
    if not rows:
        raise ValueError(f"Unknown profile role: {role!r}")
    prof = rows[0]
    ctx = AuthContext(
        role=prof["role"],
        account_id=prof["account_id"],
        display_name=prof["display_name"],
        unlocked=False,
    )
    set_active_auth(ctx)
    return ctx


def authenticate_profile(role: str, pin: str) -> AuthContext:
    """Verify PIN and return an unlocked AuthContext, updating active session auth."""
    role_key = role.lower()
    rows = execute_query("SELECT * FROM profiles WHERE role = ?", (role_key,))
    if not rows:
        raise ValueError(f"Unknown profile role: {role!r}")
    prof = rows[0]

    if not verify_pin(role_key, pin):
        with transaction() as conn:
            log_audit(
                conn,
                actor=role_key,
                action="auth_failed",
                entity="profile",
                entity_id=prof["id"],
                details={"role": role_key},
            )
        raise PermissionError(f"Invalid 4-digit PIN for {role_key} profile")

    ctx = AuthContext(
        role=prof["role"],
        account_id=prof["account_id"],
        display_name=prof["display_name"],
        unlocked=True,
    )
    set_active_auth(ctx)
    with transaction() as conn:
        log_audit(
            conn,
            actor=role_key,
            action="auth_unlocked",
            entity="profile",
            entity_id=prof["id"],
            details={"role": role_key},
        )
    return ctx


def require_parent(auth: Optional[AuthContext] = None, actor: str = "parent") -> AuthContext:
    """
    Service-layer authorization check: only an unlocked Parent may approve/reject
    requests, view the parent approval queue, disburse allowances, or change teen limits.
    """
    if actor and actor.lower() not in ("parent", "system"):
        raise PermissionError(f"Role '{actor}' is not authorized to perform parent actions")

    ctx = auth if auth is not None else get_active_auth()
    if ctx is None:
        raise PermissionError("Parent profile must be unlocked with PIN to perform this action")
    if ctx.role != "parent":
        raise PermissionError("Teen profile is not authorized to access or perform parent actions")
    if not ctx.unlocked:
        raise PermissionError("Parent profile is locked; enter 4-digit PIN to unlock")
    return ctx
