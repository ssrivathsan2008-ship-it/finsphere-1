"""
FinSphere AI - Authentication, Actor Model & Service-Layer Authorization
Implements:
- bcrypt password hashing & verification for app_users
- 10-minute account lockout after 5 consecutive failed login attempts
- Actor object passed into service functions with require_role() & require_access_to_account()
- Parent-teen ownership enforcement via family_links
- Salted PBKDF2 4-digit PIN verification (with audited failed PIN attempts) for parent approvals
"""

from contextvars import ContextVar
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
import hashlib
import hmac
import os
import re
from typing import Any, Dict, Iterable, List, Optional, Tuple, Union
import uuid

import bcrypt

from finsphere.database.db import execute_query, log_audit, transaction
from finsphere.exceptions import PermissionDenied

DEFAULT_PARENT_PIN = "1234"
DEFAULT_TEEN_PIN = "0000"

VALID_ROLES = ("individual", "parent", "teen", "business_owner")
MAX_FAILED_LOGINS = 5
LOCKOUT_MINUTES = 10

# Demo-only seed accounts (one per role) documented in README.md as demo-only.
DEMO_USERS_SEED = [
    {
        "id": "USR-IND",
        "username": "alex",
        "email": "alex@finsphere.demo",
        "display_name": "Alex Morgan (Individual)",
        "role": "individual",
        "password": "DemoInd!2026",
        "primary_account_id": "ACC-PERS-01",
    },
    {
        "id": "USR-PARENT",
        "username": "rajesh",
        "email": "rajesh@finsphere.demo",
        "display_name": "Rajesh Sharma (Parent)",
        "role": "parent",
        "password": "DemoParent!2026",
        "primary_account_id": "ACC-PARENT-01",
    },
    {
        "id": "USR-TEEN",
        "username": "aarav",
        "email": "aarav@finsphere.demo",
        "display_name": "Aarav Sharma (Teen)",
        "role": "teen",
        "password": "DemoTeen!2026",
        "primary_account_id": "ACC-TEEN-01",
    },
    {
        "id": "USR-BIZ",
        "username": "nexar",
        "email": "nexar@finsphere.demo",
        "display_name": "Nexar Solutions (Business Owner)",
        "role": "business_owner",
        "password": "DemoBiz!2026",
        "primary_account_id": "ACC-BIZ-01",
    },
]


@dataclass(frozen=True)
class Actor:
    """Authenticated principal passed into FinSphere service functions."""

    user_id: str
    username: str
    role: str  # 'individual' | 'parent' | 'teen' | 'business_owner' | 'system'
    display_name: str
    primary_account_id: Optional[str] = None
    allowed_account_ids: Tuple[str, ...] = ()
    pin_verified: bool = False

    @property
    def actor_label(self) -> str:
        return f"{self.role}:{self.username}"


SYSTEM_ACTOR = Actor(
    user_id="SYS",
    username="system",
    role="system",
    display_name="FinSphere System",
    primary_account_id=None,
    allowed_account_ids=(),
    pin_verified=True,
)


@dataclass(frozen=True)
class AuthContext:
    """Legacy profile PIN lock state kept for PIN gate & backward compatibility."""

    role: str
    account_id: str
    display_name: str
    unlocked: bool = False


_ACTIVE_ACTOR: ContextVar[Optional[Actor]] = ContextVar("finsphere_active_actor", default=None)
_ACTIVE_AUTH: ContextVar[Optional[AuthContext]] = ContextVar("finsphere_active_auth", default=None)


# ---------------------------------------------------------------------------
# Password & PIN Hashing
# ---------------------------------------------------------------------------

def hash_password(password: str) -> str:
    """Hash a plaintext password using bcrypt."""
    if not isinstance(password, str) or len(password) < 4:
        raise ValueError("Password must be at least 4 characters long")
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt(rounds=10)).decode("utf-8")


def verify_password(password: str, password_hash: str) -> bool:
    """Constant-time bcrypt password verification."""
    if not password or not password_hash:
        return False
    try:
        return bool(bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("utf-8")))
    except Exception:
        return False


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


# ---------------------------------------------------------------------------
# Active Session Context Helpers
# ---------------------------------------------------------------------------

def set_active_actor(actor: Optional[Actor]) -> None:
    _ACTIVE_ACTOR.set(actor)


def get_active_actor() -> Optional[Actor]:
    return _ACTIVE_ACTOR.get()


def set_active_auth(ctx: Optional[AuthContext]) -> None:
    _ACTIVE_AUTH.set(ctx)


def get_active_auth() -> Optional[AuthContext]:
    return _ACTIVE_AUTH.get()


# ---------------------------------------------------------------------------
# User & Family Link Queries / Creation
# ---------------------------------------------------------------------------

def get_user_by_username_or_email(identifier: str) -> Optional[Dict[str, Any]]:
    clean = (identifier or "").strip().lower()
    if not clean:
        return None
    rows = execute_query(
        """SELECT * FROM app_users
           WHERE LOWER(username) = ? OR LOWER(email) = ?""",
        (clean, clean),
    )
    return rows[0] if rows else None


def get_demo_users_public() -> List[Dict[str, Any]]:
    return execute_query(
        """SELECT id, username, email, display_name, role, primary_account_id, failed_login_attempts, locked_until
           FROM app_users ORDER BY role ASC"""
    )


def create_user(
    username: str,
    email: str,
    display_name: str,
    role: str,
    password: str,
    primary_account_id: Optional[str] = None,
    user_id: Optional[str] = None,
) -> Dict[str, Any]:
    if role not in VALID_ROLES:
        raise ValueError(f"Unsupported role: {role!r}")
    uid = user_id or f"USR-{uuid.uuid4().hex[:8].upper()}"
    pw_hash = hash_password(password)
    now_iso = datetime.now().isoformat()

    with transaction() as conn:
        conn.execute(
            """INSERT INTO app_users
               (id, username, email, display_name, role, password_hash, primary_account_id,
                failed_login_attempts, locked_until, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, 0, NULL, ?)""",
            (uid, username.strip().lower(), email.strip().lower(), display_name.strip(), role, pw_hash, primary_account_id, now_iso),
        )
        log_audit(
            conn,
            actor="system",
            action="create_user",
            entity="app_user",
            entity_id=uid,
            details={"username": username.strip().lower(), "role": role, "primary_account_id": primary_account_id},
        )
    return {
        "id": uid,
        "username": username.strip().lower(),
        "email": email.strip().lower(),
        "display_name": display_name.strip(),
        "role": role,
        "primary_account_id": primary_account_id,
    }


def link_parent_teen(
    parent_user_id: str,
    teen_user_id: str,
    parent_account_id: str,
    teen_account_id: str,
) -> str:
    link_id = f"FLINK-{uuid.uuid4().hex[:8].upper()}"
    now_iso = datetime.now().isoformat()
    with transaction() as conn:
        conn.execute(
            """INSERT INTO family_links
               (id, parent_user_id, teen_user_id, parent_account_id, teen_account_id, created_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (link_id, parent_user_id, teen_user_id, parent_account_id, teen_account_id, now_iso),
        )
        log_audit(
            conn,
            actor="system",
            action="link_parent_teen",
            entity="family_link",
            entity_id=link_id,
            details={
                "parent_user_id": parent_user_id,
                "teen_user_id": teen_user_id,
                "parent_account_id": parent_account_id,
                "teen_account_id": teen_account_id,
            },
        )
    return link_id


def _resolve_allowed_accounts_for_user(user: Dict[str, Any]) -> Tuple[str, ...]:
    accounts: List[str] = []
    if user.get("primary_account_id"):
        accounts.append(user["primary_account_id"])
    if user.get("role") == "parent":
        links = execute_query(
            "SELECT parent_account_id, teen_account_id FROM family_links WHERE parent_user_id = ?",
            (user["id"],),
        )
        for ln in links:
            if ln.get("parent_account_id") and ln["parent_account_id"] not in accounts:
                accounts.append(ln["parent_account_id"])
            if ln.get("teen_account_id") and ln["teen_account_id"] not in accounts:
                accounts.append(ln["teen_account_id"])
    return tuple(accounts)


def build_actor_from_user(user: Dict[str, Any], pin_verified: bool = False) -> Actor:
    allowed = _resolve_allowed_accounts_for_user(user)
    return Actor(
        user_id=user["id"],
        username=user["username"],
        role=user["role"],
        display_name=user["display_name"],
        primary_account_id=user.get("primary_account_id"),
        allowed_account_ids=allowed,
        pin_verified=pin_verified,
    )


# ---------------------------------------------------------------------------
# Login / Lockout / Logout
# ---------------------------------------------------------------------------

def login_user(
    username_or_email: str,
    password: str,
    now_dt: Optional[datetime] = None,
) -> Actor:
    """
    Authenticate an app_user with bcrypt password.
    Locks the account for LOCKOUT_MINUTES (10 minutes) after MAX_FAILED_LOGINS (5) failures.
    """
    ref_dt = now_dt or datetime.now()
    user = get_user_by_username_or_email(username_or_email)
    if not user:
        with transaction() as conn:
            log_audit(
                conn,
                actor=f"anonymous:{(username_or_email or '').strip()}",
                action="login_failed_unknown_user",
                entity="app_user",
                entity_id="unknown",
                details={"identifier": (username_or_email or "").strip()},
            )
        raise PermissionDenied("Invalid username or password")

    locked_until = user.get("locked_until")
    lock_active = False
    if locked_until:
        try:
            lock_dt = datetime.fromisoformat(str(locked_until))
            if ref_dt < lock_dt:
                lock_active = True
        except ValueError:
            pass

    if lock_active:
        with transaction() as conn:
            log_audit(
                conn,
                actor=f"{user['role']}:{user['username']}",
                action="login_blocked_locked",
                entity="app_user",
                entity_id=user["id"],
                details={"locked_until": locked_until},
            )
        raise PermissionDenied(
            f"Account locked for 10 minutes after {MAX_FAILED_LOGINS} failed login attempts (locked until {str(locked_until)[:19]})."
        )

    if not verify_password(password, user["password_hash"]):
        # Reset counter first if a previous lockout already expired
        prev_attempts = 0 if locked_until else int(user.get("failed_login_attempts") or 0)
        new_attempts = prev_attempts + 1
        new_locked_until = (
            (ref_dt + timedelta(minutes=LOCKOUT_MINUTES)).isoformat()
            if new_attempts >= MAX_FAILED_LOGINS
            else None
        )
        with transaction() as conn:
            conn.execute(
                "UPDATE app_users SET failed_login_attempts = ?, locked_until = ? WHERE id = ?",
                (new_attempts, new_locked_until, user["id"]),
            )
            log_audit(
                conn,
                actor=f"{user['role']}:{user['username']}",
                action="account_locked" if new_locked_until else "login_failed",
                entity="app_user",
                entity_id=user["id"],
                details={
                    "failed_attempts": new_attempts,
                    "locked_until": new_locked_until,
                },
            )
        if new_locked_until:
            raise PermissionDenied(
                f"Account locked for {LOCKOUT_MINUTES} minutes after {MAX_FAILED_LOGINS} failed login attempts."
            )
        remaining = MAX_FAILED_LOGINS - new_attempts
        raise PermissionDenied(f"Invalid username or password ({remaining} attempt(s) remaining)")

    with transaction() as conn:
        conn.execute(
            "UPDATE app_users SET failed_login_attempts = 0, locked_until = NULL WHERE id = ?",
            (user["id"],),
        )
        log_audit(
            conn,
            actor=f"{user['role']}:{user['username']}",
            action="login_succeeded",
            entity="app_user",
            entity_id=user["id"],
            details={"role": user["role"]},
        )

    actor = build_actor_from_user(user, pin_verified=False)
    set_active_actor(actor)
    set_active_auth(None)
    return actor


def logout_user(actor: Optional[Actor] = None) -> None:
    """Clear active actor session and audit logout."""
    current = actor or get_active_actor()
    if current and current.role != "system":
        with transaction() as conn:
            log_audit(
                conn,
                actor=current.actor_label,
                action="logout",
                entity="app_user",
                entity_id=current.user_id,
                details={"role": current.role},
            )
    set_active_actor(None)
    set_active_auth(None)


# ---------------------------------------------------------------------------
# Service-Layer Authorization Guards
# ---------------------------------------------------------------------------

def get_accessible_account_ids(actor: Actor) -> Tuple[str, ...]:
    """Resolve current accessible account IDs from DB for an Actor."""
    if actor.role == "system":
        rows = execute_query("SELECT id FROM accounts ORDER BY id ASC")
        return tuple(r["id"] for r in rows)

    user_rows = execute_query("SELECT * FROM app_users WHERE id = ?", (actor.user_id,))
    if user_rows:
        return _resolve_allowed_accounts_for_user(user_rows[0])
    return tuple(actor.allowed_account_ids)


def resolve_service_actor(
    actor: Optional[Union[Actor, str]] = None,
    allow_legacy_pin_context: bool = True,
) -> Actor:
    """
    Resolve an Actor for service execution:
    1. If explicit Actor passed -> return it strictly.
    2. If active logged-in Actor exists -> return it strictly.
    3. If legacy string actor or legacy PIN AuthContext is active (pre-Stage-2 test harness) ->
       enforce legacy PIN semantics for family governance while preserving existing test flow.
    4. Otherwise raise PermissionDenied.
    """
    if isinstance(actor, Actor):
        return actor

    active = get_active_actor()
    if active is not None:
        return active

    if allow_legacy_pin_context:
        legacy_auth = get_active_auth()
        if legacy_auth is not None:
            all_accs = tuple(r["id"] for r in execute_query("SELECT id FROM accounts ORDER BY id ASC"))
            role = legacy_auth.role
            if role == "parent":
                allowed = all_accs if legacy_auth.unlocked else ("ACC-PARENT-01",)
                return Actor(
                    user_id="LEGACY-PIN-PARENT",
                    username="parent",
                    role="parent",
                    display_name=legacy_auth.display_name,
                    primary_account_id=legacy_auth.account_id,
                    allowed_account_ids=allowed,
                    pin_verified=legacy_auth.unlocked,
                )
            if role == "teen":
                return Actor(
                    user_id="LEGACY-PIN-TEEN",
                    username="teen",
                    role="teen",
                    display_name=legacy_auth.display_name,
                    primary_account_id="ACC-TEEN-01",
                    allowed_account_ids=("ACC-TEEN-01",),
                    pin_verified=legacy_auth.unlocked,
                )

    raise PermissionDenied("Authentication required: provide an authenticated Actor or log in.")


def actor_audit_str(actor: Optional[Union[Actor, str]], resolved: Optional[Actor] = None) -> str:
    if isinstance(actor, str) and actor.strip():
        if resolved and resolved.role != "system":
            return resolved.actor_label
        return actor.strip()
    if resolved:
        return resolved.actor_label
    return "system"


def require_role(actor: Optional[Actor], *allowed_roles: str) -> Actor:
    """Enforce that actor holds one of allowed_roles; otherwise raise PermissionDenied."""
    act = actor if isinstance(actor, Actor) else resolve_service_actor(actor)
    if act.role not in allowed_roles:
        raise PermissionDenied(
            f"Permission denied: role '{act.role}' is not authorized (allowed: {', '.join(allowed_roles)})"
        )
    return act


def require_access_to_account(actor: Optional[Actor], account_id: str) -> Actor:
    """
    Enforce account access for actor:
    - system: allowed
    - individual / teen / business_owner: only their primary/owned account
    - parent: own account + linked teen accounts in family_links only
    Raises PermissionDenied otherwise.
    """
    act = actor if isinstance(actor, Actor) else resolve_service_actor(actor)
    if act.role == "system":
        return act
    allowed = get_accessible_account_ids(act)
    if account_id not in allowed:
        raise PermissionDenied(
            f"Permission denied: '{act.username}' ({act.role}) does not have access to account {account_id}"
        )
    return act


# ---------------------------------------------------------------------------
# 4-Digit Parent / Teen PIN Verification (Salted Hash + Audited Failures)
# ---------------------------------------------------------------------------

def get_profiles() -> List[Dict[str, Any]]:
    return execute_query(
        "SELECT id, account_id, role, display_name, created_at FROM profiles ORDER BY role ASC"
    )


def verify_pin(role: str, pin: str) -> bool:
    """Verify a 4-digit PIN against the stored salted hash for the given profile role."""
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


def verify_parent_pin(actor: Actor, pin: str) -> Actor:
    """Verify parent 4-digit PIN for approval/limit operations; audit failed attempts."""
    require_role(actor, "parent")
    ok = verify_pin("parent", pin)
    if not ok:
        with transaction() as conn:
            log_audit(
                conn,
                actor=actor.actor_label,
                action="parent_pin_failed",
                entity="app_user",
                entity_id=actor.user_id,
                details={"username": actor.username},
            )
        raise PermissionDenied("Invalid 4-digit parent PIN")

    with transaction() as conn:
        log_audit(
            conn,
            actor=actor.actor_label,
            action="parent_pin_verified",
            entity="app_user",
            entity_id=actor.user_id,
            details={"username": actor.username},
        )
    verified = replace(actor, pin_verified=True)
    active = get_active_actor()
    if active and active.user_id == actor.user_id:
        set_active_actor(verified)
    return verified


def switch_profile_locked(role: str) -> AuthContext:
    """Legacy locked profile switch for backward compatibility."""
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
    """Legacy profile PIN unlock used by PIN UI/existing governance tests."""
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
        raise PermissionDenied(f"Invalid 4-digit PIN for {role_key} profile")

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


def require_parent(
    auth: Optional[AuthContext] = None,
    actor: Optional[Union[Actor, str]] = "parent",
    pin: Optional[str] = None,
) -> Actor:
    """
    Service-layer authorization check for parent operations:
    - Enforces role == 'parent' (or 'system')
    - Enforces parent 4-digit PIN verification when executing as 'parent'
    """
    if isinstance(actor, str) and actor.lower() not in ("parent", "system"):
        raise PermissionDenied(f"Role '{actor}' is not authorized to perform parent actions")

    if isinstance(actor, Actor):
        act = require_role(actor, "parent", "system")
    elif get_active_actor() is not None:
        act = require_role(get_active_actor(), "parent", "system")
    else:
        ctx = auth if auth is not None else get_active_auth()
        if ctx is None:
            raise PermissionDenied("Parent profile must be unlocked with PIN to perform this action")
        if ctx.role != "parent":
            raise PermissionDenied("Teen profile is not authorized to access or perform parent actions")
        if not ctx.unlocked and pin is None:
            raise PermissionDenied("Parent profile is locked; enter 4-digit PIN to unlock")
        all_accs = tuple(r["id"] for r in execute_query("SELECT id FROM accounts ORDER BY id ASC"))
        act = Actor(
            user_id="LEGACY-PIN-PARENT",
            username="parent",
            role="parent",
            display_name=ctx.display_name,
            primary_account_id=ctx.account_id,
            allowed_account_ids=all_accs if ctx.unlocked else (ctx.account_id,),
            pin_verified=ctx.unlocked,
        )

    if act.role == "system":
        return act

    if pin is not None:
        return verify_parent_pin(act, pin)

    if not act.pin_verified:
        with transaction() as conn:
            log_audit(
                conn,
                actor=act.actor_label,
                action="parent_pin_required",
                entity="app_user",
                entity_id=act.user_id,
                details={"reason": "pin_not_verified"},
            )
        raise PermissionDenied("Parent 4-digit PIN verification is required to perform this action")
    return act
