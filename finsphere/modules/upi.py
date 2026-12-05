"""
FinSphere AI - UPI Payment Initiation & Tracking Module
Generates standard NPCI UPI intent URIs and QR codes, persists initiated intents
as PENDING in SQLite/Postgres, and exposes clean interfaces for verified PSP and
Account Aggregator integrations without storing PINs, OTPs, or banking passwords.

All monetary amounts are stored as integer paise (1 INR = 100 paise).
"""

from abc import ABC, abstractmethod
from datetime import datetime
import io
import re
from typing import Any, Dict, List, Optional, Union
from urllib.parse import quote, urlencode
import uuid

import qrcode

from finsphere.database.db import (
    execute_query,
    get_idempotent_result,
    log_audit,
    save_idempotent_result,
    transaction,
)
from finsphere.modules.auth import (
    Actor,
    actor_audit_str,
    get_accessible_account_ids,
    require_access_to_account,
    require_role,
    resolve_service_actor,
)
from finsphere.money import from_paise

VPA_PATTERN = re.compile(r"^[a-zA-Z0-9._-]{2,256}@[a-zA-Z0-9]{2,64}$")

PREFERRED_UPI_APPS: Dict[str, str] = {
    "Default UPI Intent (Any App)": "upi://pay",
    "Google Pay": "tez://upi/pay",
    "PhonePe": "phonepe://pay",
    "Paytm": "paytmmp://pay",
    "BHIM": "bhim://upi/pay",
}


class PSPVerificationProvider(ABC):
    """
    Interface for a verified Payment Service Provider (PSP) / Payment Gateway
    (e.g., Razorpay, Cashfree, PayU, or sponsor bank NPCI PSP API) to confirm
    UPI payment settlement via signed webhooks or status-check APIs.
    """

    @abstractmethod
    def verify_webhook_signature(self, payload: bytes, signature: str) -> bool:
        """Verify HMAC/RSA webhook signature from the PSP."""

    @abstractmethod
    def fetch_payment_status(self, reference_id: str) -> Dict[str, Any]:
        """Query the verified PSP status API for a transaction reference."""


class AccountAggregatorProvider(ABC):
    """
    Interface for RBI-licensed Account Aggregator (AA) integration to fetch
    consented bank statement transactions once FIU registration and keys exist.
    """

    @abstractmethod
    def create_consent_request(self, user_handle: str, date_from: str, date_to: str) -> Dict[str, Any]:
        """Initiate an AA consent artefact request."""

    @abstractmethod
    def fetch_fi_data(self, consent_id: str) -> List[Dict[str, Any]]:
        """Retrieve consented Financial Information (FI) transactions."""


def get_integration_requirements() -> Dict[str, List[str]]:
    """Return the credentials and regulatory approvals required for live confirmation/sync."""
    return {
        "upi_psp_confirmation": [
            "Verified merchant onboarding with an NPCI-certified PSP / Payment Aggregator",
            "Server-side API Key / Client Secret and Webhook Signing Secret (stored in server env/secrets only)",
            "Dedicated HTTPS webhook receiver endpoint (separate HTTP service, since Streamlit cannot accept external POST webhooks)",
        ],
        "account_aggregator_sync": [
            "RBI-licensed Financial Information User (FIU) registration / AA TSP onboarding",
            "Signed mTLS / JWS certificates and AA client credentials",
            "Explicit user consent artefact approval flow",
        ],
    }


def validate_vpa(vpa: str) -> str:
    """Validate UPI Virtual Payment Address (e.g. merchant@upi, name@okicici)."""
    if not isinstance(vpa, str):
        raise ValueError("UPI ID (VPA) must be a string")
    cleaned = vpa.strip()
    if not cleaned or not VPA_PATTERN.fullmatch(cleaned):
        raise ValueError(
            "Invalid UPI ID (VPA). Expected format like 'merchant@upi' or 'name@okicici'."
        )
    return cleaned


def generate_reference_id() -> str:
    """Generate a unique alphanumeric UPI transaction reference ID."""
    stamp = datetime.now().strftime("%Y%m%d%H%M%S")
    return f"FSUPI{stamp}{uuid.uuid4().hex[:6].upper()}"


def format_upi_amount(amount_paise: int) -> str:
    """Convert integer paise to UPI URI decimal rupee string (e.g. 10050 -> '100.50')."""
    paise = int(amount_paise)
    if paise <= 0:
        raise ValueError("Payment amount must be greater than zero")
    rupees = from_paise(paise)
    return f"{rupees:.2f}"


def build_upi_uri(
    recipient_upi_id: str,
    recipient_name: str,
    amount_paise: int,
    description: str = "",
    reference_id: Optional[str] = None,
    currency: str = "INR",
) -> str:
    """Construct a standard NPCI UPI payment intent URI (upi://pay?...)."""
    vpa = validate_vpa(recipient_upi_id)
    payee_name = (recipient_name or "").strip()
    if not payee_name:
        raise ValueError("Recipient name cannot be empty")
    if currency != "INR":
        raise ValueError("Only INR currency is supported for UPI payments")

    amount_str = format_upi_amount(amount_paise)
    ref_id = (reference_id or generate_reference_id()).strip()
    note = (description or f"Payment to {payee_name}").strip()[:80]

    params = {
        "pa": vpa,
        "pn": payee_name,
        "am": amount_str,
        "cu": "INR",
        "tn": note,
        "tr": ref_id,
    }
    query = urlencode(params, quote_via=quote)
    return f"upi://pay?{query}"


def build_preferred_app_uri(standard_upi_uri: str, preferred_app: str) -> str:
    """Adapt standard upi://pay URI to a selected app scheme where supported."""
    prefix = PREFERRED_UPI_APPS.get(preferred_app, "upi://pay")
    if standard_upi_uri.startswith("upi://pay"):
        return prefix + standard_upi_uri[len("upi://pay"):]
    return standard_upi_uri


def generate_upi_qr_png(upi_uri: str) -> bytes:
    """Render a scannable PNG QR code for the given UPI URI."""
    if not upi_uri or "upi://pay?" not in upi_uri:
        raise ValueError("A valid standard upi://pay URI is required to generate a QR code")
    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=8,
        border=2,
    )
    qr.add_data(upi_uri)
    qr.make(fit=True)
    img = qr.make_image(fill_color="#0B0D12", back_color="#FFFFFF")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def initiate_upi_payment(
    account_id: str,
    recipient_upi_id: str,
    recipient_name: str,
    amount_paise: int,
    description: str = "",
    preferred_app: str = "Default UPI Intent (Any App)",
    idempotency_key: Optional[str] = None,
    actor: Optional[Union[Actor, str]] = "user",
) -> Dict[str, Any]:
    """
    Validate and initiate a UPI payment intent.
    Always persists status='PENDING' without modifying account balance;
    actual confirmation requires a verified PSP webhook or status API.
    """
    act = resolve_service_actor(actor)
    require_role(act, "individual", "parent", "business_owner", "system")
    require_access_to_account(act, account_id)
    audit_actor = actor_audit_str(actor, act)
    vpa = validate_vpa(recipient_upi_id)
    payee_name = (recipient_name or "").strip()
    if not payee_name:
        raise ValueError("Recipient name cannot be empty")
    paise = int(amount_paise)
    if paise <= 0:
        raise ValueError("Payment amount must be positive paise")
    if preferred_app not in PREFERRED_UPI_APPS:
        preferred_app = "Default UPI Intent (Any App)"

    with transaction() as conn:
        cached = get_idempotent_result(conn, idempotency_key, "upi.initiate_upi_payment")
        if cached is not None:
            cached["qr_png_bytes"] = generate_upi_qr_png(cached["upi_uri"])
            return cached

        acc = conn.execute("SELECT id FROM accounts WHERE id = ?", (account_id,)).fetchone()
        if not acc:
            raise ValueError(f"Account not found: {account_id}")

        pay_id = f"UPI-{uuid.uuid4().hex[:8].upper()}"
        ref_id = generate_reference_id()
        clean_desc = (description or f"UPI Payment to {payee_name}").strip()
        upi_uri = build_upi_uri(
            recipient_upi_id=vpa,
            recipient_name=payee_name,
            amount_paise=paise,
            description=clean_desc,
            reference_id=ref_id,
        )
        app_uri = build_preferred_app_uri(upi_uri, preferred_app)
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        conn.execute(
            """INSERT INTO upi_payments
               (id, account_id, reference_id, recipient_name, recipient_upi_id, amount,
                currency, description, preferred_app, upi_uri, status, psp_provider,
                idempotency_key, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, 'INR', ?, ?, ?, 'PENDING',
                       'Unverified Intent (No PSP)', ?, ?, ?)""",
            (
                pay_id,
                account_id,
                ref_id,
                payee_name,
                vpa,
                paise,
                clean_desc,
                preferred_app,
                upi_uri,
                idempotency_key,
                now_str,
                now_str,
            ),
        )

        persisted = {
            "id": pay_id,
            "account_id": account_id,
            "reference_id": ref_id,
            "recipient_name": payee_name,
            "recipient_upi_id": vpa,
            "amount": paise,
            "currency": "INR",
            "description": clean_desc,
            "preferred_app": preferred_app,
            "upi_uri": upi_uri,
            "app_uri": app_uri,
            "status": "PENDING",
            "psp_provider": "Unverified Intent (No PSP)",
            "created_at": now_str,
            "updated_at": now_str,
        }
        log_audit(
            conn,
            actor=audit_actor,
            action="initiate_upi_payment",
            entity="upi_payment",
            entity_id=pay_id,
            details={
                "account_id": account_id,
                "reference_id": ref_id,
                "recipient_upi_id": vpa,
                "amount": paise,
                "status": "PENDING",
            },
        )
        save_idempotent_result(conn, idempotency_key, "upi.initiate_upi_payment", persisted)

    persisted["qr_png_bytes"] = generate_upi_qr_png(persisted["upi_uri"])
    return persisted


def get_upi_payments(
    account_id: Optional[str] = None,
    status: Optional[str] = None,
    limit: int = 100,
    actor: Optional[Actor] = None,
) -> List[Dict[str, Any]]:
    """Fetch initiated UPI payment tracking records using parameterized SQL scoped to actor."""
    act = resolve_service_actor(actor)
    clauses = []
    params: List[Any] = []
    if account_id:
        require_access_to_account(act, account_id)
        clauses.append("account_id = ?")
        params.append(account_id)
    elif act.role != "system" and not act.user_id.startswith("LEGACY-PIN"):
        allowed = list(get_accessible_account_ids(act))
        if not allowed:
            return []
        placeholders = ", ".join(["?"] * len(allowed))
        clauses.append(f"account_id IN ({placeholders})")
        params.extend(allowed)
    if status and status != "All":
        clauses.append("status = ?")
        params.append(status)

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(int(limit))
    return execute_query(
        f"SELECT * FROM upi_payments {where_sql} ORDER BY created_at DESC LIMIT ?",
        tuple(params),
    )
