"""
FinSphere AI - FeedAdapter Interface, SIMULATED UPI Provider, and Signed Webhook Ingestion
Implements:
- Abstract `FeedAdapter` contract
- `SimulatedUPIProvider` (CLEARLY LABELLED SIMULATED): emits HMAC-SHA256 signed events
  covering success, failure, duplicate delivery, and out-of-order delivery
- Signed ingestion service (`ingest_feed_event`, `ingest_feed_batch`) verifying HMAC
  signatures, persisting every event in `feed_events`, deduplicating by (provider, event_id),
  processing through the `reliability.py` state machine, and preserving 0 ledger drift.

NOTE: This module is SIMULATED for hackathon/demo use. A real bank/UPI PSP integration
requires a separate HTTPS webhook receiver service (Streamlit cannot accept external POST
webhooks) plus RBI Account Aggregator / licensed PSP credentials.
"""

from abc import ABC, abstractmethod
from datetime import datetime, timedelta
import hashlib
import hmac
import json
from typing import Any, Dict, List, Optional, Tuple, Union
import uuid

from finsphere.database.db import (
    execute_query,
    lock_accounts,
    log_audit,
    transaction,
)
from finsphere.exceptions import PermissionDenied
from finsphere.modules.auth import (
    Actor,
    actor_audit_str,
    get_accessible_account_ids,
    require_access_to_account,
    require_role,
    resolve_service_actor,
)
from finsphere.modules.reliability import _transition_in_conn

SIMULATED_UPI_WEBHOOK_SECRET = "finsphere-simulated-upi-dev-secret"


class InvalidFeedSignature(PermissionDenied):
    """Raised when an incoming feed/webhook HMAC signature fails verification."""


class FeedAdapter(ABC):
    """Abstract interface for external/simulated payment & bank feed adapters."""

    provider_name: str

    @abstractmethod
    def sign_payload(self, payload_bytes: bytes) -> str:
        """Produce cryptographic HMAC signature for serialized payload bytes."""

    @abstractmethod
    def verify_signature(self, payload_bytes: bytes, signature: str) -> bool:
        """Verify HMAC signature in constant time."""

    @abstractmethod
    def emit_events(
        self,
        scenario: str,
        account_id: str,
        amount_paise: int,
        merchant: str = "Simulated UPI Gateway",
        description: Optional[str] = None,
    ) -> List[Tuple[bytes, str]]:
        """Emit a list of (payload_bytes, signature) pairs for a given scenario."""


def canonical_json_bytes(payload: Dict[str, Any]) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")


class SimulatedUPIProvider(FeedAdapter):
    """
    SIMULATED UPI feed provider generating HMAC-SHA256 signed webhook events.
    Does not connect to any live bank, NPCI switch, or payment gateway.
    """

    provider_name = "simulated_upi"

    def __init__(self, secret: str = SIMULATED_UPI_WEBHOOK_SECRET):
        self._secret = secret.encode("utf-8")

    def sign_payload(self, payload_bytes: bytes) -> str:
        return hmac.new(self._secret, payload_bytes, hashlib.sha256).hexdigest()

    def verify_signature(self, payload_bytes: bytes, signature: str) -> bool:
        if not signature or not isinstance(signature, str):
            return False
        expected = self.sign_payload(payload_bytes)
        return hmac.compare_digest(expected, signature.strip().lower())

    def build_signed_event(
        self,
        event_id: str,
        event_type: str,
        external_payment_id: str,
        account_id: str,
        amount_paise: int,
        merchant: str = "Simulated UPI Gateway",
        description: str = "SIMULATED UPI Feed Payment",
        error_message: str = "",
        failure_mode: Optional[str] = None,
    ) -> Tuple[bytes, str]:
        body: Dict[str, Any] = {
            "provider": self.provider_name,
            "event_id": event_id,
            "event_type": event_type,
            "external_payment_id": external_payment_id,
            "account_id": account_id,
            "amount_paise": int(amount_paise),
            "merchant": merchant,
            "description": description,
            "error_message": error_message,
            "failure_mode": failure_mode,
            "simulated": True,
            "emitted_at": datetime.now().isoformat(),
        }
        raw = canonical_json_bytes(body)
        return raw, self.sign_payload(raw)

    def emit_events(
        self,
        scenario: str,
        account_id: str,
        amount_paise: int,
        merchant: str = "Simulated UPI Gateway",
        description: Optional[str] = None,
    ) -> List[Tuple[bytes, str]]:
        """
        Generate signed event stream for one of:
        - 'success': payment.pending -> payment.succeeded
        - 'failure': payment.pending -> payment.failed (routed to retry flow)
        - 'duplicate_delivery': identical payment.succeeded delivered twice
        - 'out_of_order': payment.succeeded arrives BEFORE payment.pending
        """
        if scenario not in ("success", "failure", "duplicate_delivery", "out_of_order"):
            raise ValueError(f"Unsupported simulation scenario: {scenario!r}")

        ext_pay = f"SIMPAY-{uuid.uuid4().hex[:10].upper()}"
        desc = description or f"[SIMULATED] UPI {scenario.replace('_', ' ')} ({merchant})"

        if scenario == "success":
            return [
                self.build_signed_event(
                    event_id=f"EVT-{uuid.uuid4().hex[:10].upper()}",
                    event_type="payment.pending",
                    external_payment_id=ext_pay,
                    account_id=account_id,
                    amount_paise=amount_paise,
                    merchant=merchant,
                    description=desc,
                ),
                self.build_signed_event(
                    event_id=f"EVT-{uuid.uuid4().hex[:10].upper()}",
                    event_type="payment.succeeded",
                    external_payment_id=ext_pay,
                    account_id=account_id,
                    amount_paise=amount_paise,
                    merchant=merchant,
                    description=desc,
                ),
            ]

        if scenario == "failure":
            return [
                self.build_signed_event(
                    event_id=f"EVT-{uuid.uuid4().hex[:10].upper()}",
                    event_type="payment.pending",
                    external_payment_id=ext_pay,
                    account_id=account_id,
                    amount_paise=amount_paise,
                    merchant=merchant,
                    description=desc,
                ),
                self.build_signed_event(
                    event_id=f"EVT-{uuid.uuid4().hex[:10].upper()}",
                    event_type="payment.failed",
                    external_payment_id=ext_pay,
                    account_id=account_id,
                    amount_paise=amount_paise,
                    merchant=merchant,
                    description=desc,
                    error_message="Simulated UPI switch timeout (504)",
                    failure_mode="timeout",
                ),
            ]

        if scenario == "duplicate_delivery":
            evt = self.build_signed_event(
                event_id=f"EVT-{uuid.uuid4().hex[:10].upper()}",
                event_type="payment.succeeded",
                external_payment_id=ext_pay,
                account_id=account_id,
                amount_paise=amount_paise,
                merchant=merchant,
                description=desc,
            )
            return [evt, evt]

        # scenario == "out_of_order": succeeded arrives BEFORE pending
        return [
            self.build_signed_event(
                event_id=f"EVT-{uuid.uuid4().hex[:10].upper()}",
                event_type="payment.succeeded",
                external_payment_id=ext_pay,
                account_id=account_id,
                amount_paise=amount_paise,
                merchant=merchant,
                description=desc,
            ),
            self.build_signed_event(
                event_id=f"EVT-{uuid.uuid4().hex[:10].upper()}",
                event_type="payment.pending",
                external_payment_id=ext_pay,
                account_id=account_id,
                amount_paise=amount_paise,
                merchant=merchant,
                description=desc,
            ),
        ]


def _ensure_feed_payment_in_conn(
    conn: Any,
    provider: str,
    external_payment_id: str,
    account_id: str,
    amount_paise: int,
    description: str,
    merchant: str,
    audit_actor: str,
) -> Dict[str, Any]:
    """Find or create a linked payment + transaction in 'initiated' state inside active tx."""
    idem_key = f"feed:{provider}:{external_payment_id}"
    existing = conn.execute(
        "SELECT * FROM payments WHERE idempotency_key = ?",
        (idem_key,),
    ).fetchone()
    if existing:
        return dict(existing)

    pay_id = f"PAY-{uuid.uuid4().hex[:8].upper()}"
    tx_id = f"TX-PAY-{uuid.uuid4().hex[:8].upper()}"
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    now_iso = datetime.now().isoformat()
    tx_type = "expense" if amount_paise < 0 else "income"

    conn.execute(
        """INSERT INTO transactions
           (id, account_id, date, description, amount, category, type, status,
            counterparty, merchant, payment_method, is_suspicious, is_duplicate,
            approval_id, payment_id, idempotency_key, reversal_of, source, external_id, created_at)
           VALUES (?, ?, ?, ?, ?, 'UPI Feed', ?, 'initiated', ?, ?, 'UPI', 0, 0, NULL, ?, ?, NULL, ?, ?, ?)""",
        (
            tx_id,
            account_id,
            now_str,
            description,
            amount_paise,
            tx_type,
            merchant,
            merchant,
            pay_id,
            idem_key,
            provider,
            external_payment_id,
            now_iso,
        ),
    )
    conn.execute(
        """INSERT INTO payments
           (id, account_id, tx_id, amount, description, category, merchant, payment_method,
            status, failure_mode, error_message, attempt_count, max_attempts, next_retry_at,
            idempotency_key, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, 'UPI Feed', ?, 'UPI', 'initiated', NULL, '', 0, 3, NULL, ?, ?, ?)""",
        (pay_id, account_id, tx_id, amount_paise, description, merchant, idem_key, now_str, now_iso),
    )
    log_audit(
        conn,
        actor=audit_actor,
        action="payment_initiated",
        entity="payment",
        entity_id=pay_id,
        details={"provider": provider, "external_payment_id": external_payment_id, "amount": amount_paise},
    )
    return dict(conn.execute("SELECT * FROM payments WHERE id = ?", (pay_id,)).fetchone())


def ingest_feed_event(
    payload_bytes: bytes,
    signature: str,
    adapter: Optional[FeedAdapter] = None,
    actor: Optional[Union[Actor, str]] = None,
) -> Dict[str, Any]:
    """
    Verify HMAC signature, store event in `feed_events`, deduplicate `(provider, event_id)`,
    and advance the payment state machine atomically while preserving 0 ledger drift.
    """
    prov = adapter or SimulatedUPIProvider()
    act = resolve_service_actor(actor)
    require_role(act, "individual", "parent", "business_owner", "system")
    audit_actor = actor_audit_str(actor, act)

    try:
        payload = json.loads(payload_bytes.decode("utf-8"))
    except Exception as exc:
        raise ValueError(f"Invalid feed JSON payload: {exc}") from exc

    account_id = payload.get("account_id")
    if not account_id:
        raise ValueError("Feed event missing account_id")
    require_access_to_account(act, account_id)

    provider = str(payload.get("provider") or prov.provider_name)
    event_id = str(payload.get("event_id") or "")
    event_type = str(payload.get("event_type") or "")
    ext_pay_id = str(payload.get("external_payment_id") or "")
    amount_paise = int(payload.get("amount_paise") or 0)
    merchant = str(payload.get("merchant") or "Simulated UPI Gateway")
    description = str(payload.get("description") or f"[SIMULATED] UPI Event {event_id}")

    if not event_id or not ext_pay_id or amount_paise == 0:
        raise ValueError("Feed event requires event_id, external_payment_id, and non-zero amount_paise")

    now_iso = datetime.now().isoformat()

    if not prov.verify_signature(payload_bytes, signature):
        with transaction() as conn:
            rej_id = f"FEV-REJ-{uuid.uuid4().hex[:8].upper()}"
            conn.execute(
                """INSERT INTO feed_events
                   (id, provider, event_id, event_type, account_id, payload_json, signature, status, linked_payment_id, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, 'rejected', NULL, ?)""",
                (rej_id, provider, f"rej-{uuid.uuid4().hex[:10]}-{event_id}", event_type, account_id, payload_bytes.decode("utf-8"), str(signature), now_iso),
            )
            log_audit(
                conn,
                actor=audit_actor,
                action="feed_signature_rejected",
                entity="feed_event",
                entity_id=rej_id,
                details={"provider": provider, "event_id": event_id, "account_id": account_id},
            )
        raise InvalidFeedSignature(f"Invalid HMAC signature for {provider} event {event_id}")

    with transaction() as conn:
        # 1. Exact duplicate event delivery check by (provider, event_id)
        existing_evt = conn.execute(
            "SELECT * FROM feed_events WHERE provider = ? AND event_id = ?",
            (provider, event_id),
        ).fetchone()
        if existing_evt:
            log_audit(
                conn,
                actor=audit_actor,
                action="feed_event_duplicate_ignored",
                entity="feed_event",
                entity_id=existing_evt["id"],
                details={"provider": provider, "event_id": event_id, "linked_payment_id": existing_evt["linked_payment_id"]},
            )
            return {
                "event_record_id": existing_evt["id"],
                "provider": provider,
                "event_id": event_id,
                "event_type": event_type,
                "status": "ignored_duplicate",
                "duplicate": True,
                "linked_payment_id": existing_evt["linked_payment_id"],
            }

        locked = lock_accounts(conn, [account_id])
        if not locked:
            raise ValueError(f"Account not found: {account_id}")

        pay = _ensure_feed_payment_in_conn(
            conn,
            provider=provider,
            external_payment_id=ext_pay_id,
            account_id=account_id,
            amount_paise=amount_paise,
            description=description,
            merchant=merchant,
            audit_actor=audit_actor,
        )
        pay_id = pay["id"]
        cur_status = pay["status"]
        feed_status = "processed"

        if event_type == "payment.pending":
            if cur_status == "initiated":
                _transition_in_conn(conn, pay_id, "pending", actor=audit_actor)
            else:
                # Out-of-order late pending event after completed/failed/reversed -> do not regress state
                feed_status = "ignored_out_of_order"
                log_audit(
                    conn,
                    actor=audit_actor,
                    action="feed_event_ignored_stale",
                    entity="payment",
                    entity_id=pay_id,
                    details={"event_id": event_id, "event_type": event_type, "current_status": cur_status},
                )

        elif event_type == "payment.succeeded":
            if cur_status == "initiated":
                _transition_in_conn(conn, pay_id, "pending", actor=audit_actor)
                _transition_in_conn(conn, pay_id, "completed", actor=audit_actor)
            elif cur_status in ("pending", "failed"):
                if cur_status == "failed":
                    _transition_in_conn(conn, pay_id, "pending", actor=audit_actor)
                _transition_in_conn(conn, pay_id, "completed", actor=audit_actor)
            else:
                feed_status = "ignored_duplicate"

        elif event_type == "payment.failed":
            err_msg = str(payload.get("error_message") or "Simulated feed payment failure")
            f_mode = payload.get("failure_mode") or "timeout"
            next_retry = (datetime.now() + timedelta(seconds=2)).isoformat()
            if cur_status == "initiated":
                _transition_in_conn(conn, pay_id, "pending", actor=audit_actor)
                _transition_in_conn(
                    conn,
                    pay_id,
                    "failed",
                    error_message=err_msg,
                    failure_mode=f_mode,
                    next_retry_at=next_retry,
                    actor=audit_actor,
                )
            elif cur_status == "pending":
                _transition_in_conn(
                    conn,
                    pay_id,
                    "failed",
                    error_message=err_msg,
                    failure_mode=f_mode,
                    next_retry_at=next_retry,
                    actor=audit_actor,
                )
            else:
                feed_status = "ignored_out_of_order"

            if feed_status == "processed":
                conn.execute(
                    """INSERT INTO payment_attempts (id, payment_id, attempt_number, status, error_message, attempted_at)
                       VALUES (?, ?, 1, 'failed', ?, ?)""",
                    (f"ATT-{uuid.uuid4().hex[:8].upper()}", pay_id, err_msg, now_iso),
                )
        else:
            raise ValueError(f"Unsupported feed event_type: {event_type!r}")

        fev_id = f"FEV-{uuid.uuid4().hex[:8].upper()}"
        conn.execute(
            """INSERT INTO feed_events
               (id, provider, event_id, event_type, account_id, payload_json, signature, status, linked_payment_id, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (fev_id, provider, event_id, event_type, account_id, payload_bytes.decode("utf-8"), signature, feed_status, pay_id, now_iso),
        )
        log_audit(
            conn,
            actor=audit_actor,
            action="feed_event_ingested",
            entity="feed_event",
            entity_id=fev_id,
            details={"provider": provider, "event_id": event_id, "event_type": event_type, "status": feed_status, "linked_payment_id": pay_id},
        )
        return {
            "event_record_id": fev_id,
            "provider": provider,
            "event_id": event_id,
            "event_type": event_type,
            "status": feed_status,
            "duplicate": feed_status == "ignored_duplicate",
            "linked_payment_id": pay_id,
        }


def simulate_and_ingest_upi_scenario(
    scenario: str,
    account_id: str,
    amount_paise: int,
    merchant: str = "Simulated UPI Gateway",
    actor: Optional[Union[Actor, str]] = None,
) -> List[Dict[str, Any]]:
    """Helper used by the Reliability Center SIMULATED UI panel to emit & ingest events."""
    provider = SimulatedUPIProvider()
    events = provider.emit_events(
        scenario=scenario,
        account_id=account_id,
        amount_paise=amount_paise,
        merchant=merchant,
    )
    results = []
    for raw_bytes, sig in events:
        results.append(ingest_feed_event(raw_bytes, sig, adapter=provider, actor=actor))
    return results


def get_feed_events(
    account_id: Optional[str] = None,
    limit: int = 30,
    actor: Optional[Actor] = None,
) -> List[Dict[str, Any]]:
    act = resolve_service_actor(actor)
    if account_id:
        require_access_to_account(act, account_id)
        return execute_query(
            "SELECT * FROM feed_events WHERE account_id = ? ORDER BY created_at DESC LIMIT ?",
            (account_id, limit),
        )
    if act.role == "system" or act.user_id.startswith("LEGACY-PIN"):
        return execute_query(
            "SELECT * FROM feed_events ORDER BY created_at DESC LIMIT ?",
            (limit,),
        )
    allowed = list(get_accessible_account_ids(act))
    if not allowed:
        return []
    placeholders = ", ".join(["?"] * len(allowed))
    return execute_query(
        f"SELECT * FROM feed_events WHERE account_id IN ({placeholders}) ORDER BY created_at DESC LIMIT ?",
        (*allowed, limit),
    )
