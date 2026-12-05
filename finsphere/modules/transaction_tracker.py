"""
FinSphere AI - CSV Statement Import & Unified Transaction Tracker
Handles bank CSV uploads, dynamic column mapping, SHA-256 batch & row
deduplication, search/filtering over the canonical `transactions` table,
monthly summaries, and AI transaction intelligence reuse.

IMPORTANT: Uses manual bank CSV imports only. Does not claim live Google Pay
or external bank transaction-history access.
"""

from collections import defaultdict
import csv
from datetime import datetime
import hashlib
import io
import re
from typing import Any, Dict, List, Optional, Tuple, Union
import uuid

from finsphere.database.db import (
    execute_query,
    get_idempotent_result,
    lock_accounts,
    log_audit,
    save_idempotent_result,
    transaction,
)
from finsphere.exceptions import FinSphereError
from finsphere.modules.ai_engine import (
    analyze_spending_patterns,
    detect_anomalies,
    detect_duplicates,
    forecast_cash_flow,
    generate_financial_recommendations,
    intelligent_categorize,
)
from finsphere.modules.auth import (
    Actor,
    actor_audit_str,
    get_accessible_account_ids,
    require_access_to_account,
    require_role,
    resolve_service_actor,
)
from finsphere.modules.personal import get_budgets
from finsphere.modules.pipeline import (
    emit_post_insert_alerts,
    evaluate_pre_insert_flags,
)
from finsphere.money import to_paise


class DuplicateCSVImportError(FinSphereError):
    """Raised when the exact same CSV file was already imported for this account."""


class CSVValidationError(FinSphereError):
    """Raised when an uploaded CSV file is malformed or missing required columns."""


_HEADER_ALIASES: Dict[str, Tuple[str, ...]] = {
    "date": (
        "date",
        "tx_date",
        "txn date",
        "transaction date",
        "value date",
        "posted date",
        "posting date",
        "timestamp",
    ),
    "description": (
        "description",
        "narration",
        "particulars",
        "memo",
        "details",
        "remarks",
        "transaction remarks",
        "title",
    ),
    "amount": (
        "amount",
        "amt",
        "transaction amount",
        "txn amount",
        "value",
    ),
    "debit": (
        "debit",
        "withdrawal",
        "withdrawal amt",
        "debit amount",
        "dr",
    ),
    "credit": (
        "credit",
        "deposit",
        "deposit amt",
        "credit amount",
        "cr",
    ),
    "counterparty": (
        "counterparty",
        "merchant",
        "payee",
        "beneficiary",
        "to/from",
        "name",
    ),
    "payment_method": (
        "payment_method",
        "payment method",
        "mode",
        "channel",
        "method",
        "instrument",
    ),
    "category": (
        "category",
        "cat",
        "tag",
    ),
    "type": (
        "type",
        "tx_type",
        "dr/cr",
        "drcr",
        "direction",
    ),
}

_DATE_FORMATS: Tuple[str, ...] = (
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%d",
    "%d-%m-%Y %H:%M:%S",
    "%d-%m-%Y",
    "%d/%m/%Y %H:%M:%S",
    "%d/%m/%Y",
    "%Y/%m/%d",
    "%d %b %Y",
    "%d-%b-%Y",
    "%d %B %Y",
    "%m/%d/%Y",
)


def compute_csv_hash(csv_bytes: bytes) -> str:
    """Return canonical SHA-256 hex digest of raw uploaded CSV bytes."""
    if not isinstance(csv_bytes, (bytes, bytearray)):
        raise CSVValidationError("CSV payload must be bytes")
    return hashlib.sha256(bytes(csv_bytes)).hexdigest()


def _decode_csv_text(csv_bytes: bytes) -> str:
    if not csv_bytes or not csv_bytes.strip():
        raise CSVValidationError("Uploaded CSV file is empty")
    for encoding in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            text = csv_bytes.decode(encoding)
            if text.strip():
                return text
        except UnicodeDecodeError:
            continue
    raise CSVValidationError("Unable to decode CSV file as UTF-8 or Latin-1 text")


def detect_csv_columns(fieldnames: List[str]) -> Dict[str, Optional[str]]:
    """Auto-detect standard bank statement columns from CSV header names."""
    normalized = {col.strip().lower(): col for col in fieldnames if col and col.strip()}
    detected: Dict[str, Optional[str]] = {key: None for key in _HEADER_ALIASES}
    used_cols: set[str] = set()

    # Pass 1: exact alias matches across all targets (prevents 'cr' in 'description' etc.)
    for target, aliases in _HEADER_ALIASES.items():
        for alias in aliases:
            if alias in normalized and normalized[alias] not in used_cols:
                detected[target] = normalized[alias]
                used_cols.add(normalized[alias])
                break

    # Pass 2: word-boundary token match on remaining unclaimed columns
    for target, aliases in _HEADER_ALIASES.items():
        if detected[target] is not None:
            continue
        for norm_name, raw_name in normalized.items():
            if raw_name in used_cols:
                continue
            if any(re.search(rf"\b{re.escape(alias)}\b", norm_name) for alias in aliases):
                detected[target] = raw_name
                used_cols.add(raw_name)
                break

    return detected


def parse_csv_date(raw_value: Any) -> str:
    """Parse common bank statement date formats into 'YYYY-MM-DD HH:MM:SS'."""
    text = str(raw_value or "").strip()
    if not text:
        raise ValueError("Missing transaction date")

    # Handle ISO strings with timezone suffix cleanly
    clean = re.sub(r"([+-]\d{2}:?\d{2}|Z)$", "", text).strip()
    for fmt in _DATE_FORMATS:
        try:
            dt = datetime.strptime(clean, fmt)
            return dt.strftime("%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue

    raise ValueError(f"Unrecognized date format: {text!r}")


def _parse_money_cell(raw_value: Any) -> Optional[int]:
    """Parse monetary text like '₹1,250.50' or '(450.00)' into signed integer paise."""
    if raw_value is None:
        return None
    text = str(raw_value).strip()
    if not text or text in ("-", "--", "N/A", "nan", "None"):
        return None

    negative = False
    if text.startswith("(") and text.endswith(")"):
        negative = True
        text = text[1:-1].strip()

    cleaned = re.sub(r"[₹$,\s]|INR", "", text, flags=re.IGNORECASE).strip()
    if not cleaned:
        return None

    # Handle trailing Cr/Dr markers
    upper = cleaned.upper()
    if upper.endswith("DR"):
        negative = True
        cleaned = cleaned[:-2].strip()
    elif upper.endswith("CR"):
        cleaned = cleaned[:-2].strip()

    val = to_paise(cleaned)
    return -abs(val) if negative else val


def _extract_signed_amount_paise(
    row: Dict[str, Any],
    column_map: Dict[str, Optional[str]],
) -> Tuple[int, str]:
    """
    Resolve signed amount in integer paise and ('income' | 'expense') from either
    a single signed amount column or separate debit/credit columns.
    """
    amt_col = column_map.get("amount")
    debit_col = column_map.get("debit")
    credit_col = column_map.get("credit")
    type_col = column_map.get("type")

    debit_paise = _parse_money_cell(row.get(debit_col)) if debit_col else None
    credit_paise = _parse_money_cell(row.get(credit_col)) if credit_col else None

    if debit_col or credit_col:
        d_val = abs(debit_paise) if debit_paise else 0
        c_val = abs(credit_paise) if credit_paise else 0
        if c_val > 0 and d_val == 0:
            return c_val, "income"
        if d_val > 0 and c_val == 0:
            return -d_val, "expense"
        if c_val > 0 and d_val > 0:
            net = c_val - d_val
            if net == 0:
                raise ValueError("Debit and Credit cancel out to zero")
            return net, ("income" if net > 0 else "expense")

    if amt_col:
        raw_amt = _parse_money_cell(row.get(amt_col))
        if raw_amt is None or raw_amt == 0:
            raise ValueError("Missing or zero transaction amount")

        raw_type = str(row.get(type_col) or "").strip().lower() if type_col else ""
        if raw_type in ("debit", "dr", "expense", "withdrawal", "out"):
            return -abs(raw_amt), "expense"
        if raw_type in ("credit", "cr", "income", "deposit", "in"):
            return abs(raw_amt), "income"

        return raw_amt, ("income" if raw_amt > 0 else "expense")

    raise ValueError("Could not resolve amount from row")


def _build_external_id(
    account_id: str,
    tx_date: str,
    signed_amount: int,
    description: str,
    occurrence: int,
) -> str:
    norm_desc = " ".join(description.lower().split())
    payload = f"{account_id}|{tx_date[:10]}|{signed_amount}|{norm_desc}|{occurrence}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


def preview_csv_statement(
    csv_bytes: bytes,
    account_id: str,
    column_map: Optional[Dict[str, Optional[str]]] = None,
    actor: Optional[Actor] = None,
) -> Dict[str, Any]:
    """
    Parse, validate, and dry-run a CSV bank statement without writing to SQLite.
    Computes file hash, batch duplicate status, row-level external_id deduplication,
    auto-categorization preview, and valid/duplicate/invalid counts.
    """
    act = resolve_service_actor(actor)
    require_access_to_account(act, account_id)
    file_hash = compute_csv_hash(csv_bytes)
    text = _decode_csv_text(csv_bytes)

    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise CSVValidationError("CSV header row is missing")

    headers = [h for h in reader.fieldnames if h is not None]
    detected = detect_csv_columns(headers)
    effective_map: Dict[str, Optional[str]] = {**detected, **(column_map or {})}

    if not effective_map.get("date"):
        raise CSVValidationError("CSV is missing a mapped Date column")
    if not effective_map.get("description"):
        raise CSVValidationError("CSV is missing a mapped Description column")
    if not (
        effective_map.get("amount")
        or effective_map.get("debit")
        or effective_map.get("credit")
    ):
        raise CSVValidationError("CSV must map Amount or Debit/Credit columns")

    existing_batches = execute_query(
        "SELECT id, filename, created_at FROM csv_import_batches WHERE account_id = ? AND file_hash = ?",
        (account_id, file_hash),
    )
    batch_already_imported = bool(existing_batches)

    existing_ext_rows = execute_query(
        "SELECT external_id FROM transactions WHERE account_id = ? AND external_id IS NOT NULL",
        (account_id,),
    )
    existing_ext_ids = {r["external_id"] for r in existing_ext_rows}

    occurrence_counter: Dict[Tuple[str, int, str], int] = defaultdict(int)
    parsed_rows: List[Dict[str, Any]] = []
    counts = {"total": 0, "new": 0, "duplicate": 0, "invalid": 0}

    for idx, raw_row in enumerate(reader, start=1):
        # Skip completely blank trailing lines
        if not any(str(v or "").strip() for v in raw_row.values()):
            continue

        counts["total"] += 1
        desc_col = effective_map["description"]
        date_col = effective_map["date"]
        cparty_col = effective_map.get("counterparty")
        method_col = effective_map.get("payment_method")
        cat_col = effective_map.get("category")

        raw_desc = str(raw_row.get(desc_col) or "").strip()
        raw_date = raw_row.get(date_col)
        raw_cparty = str(raw_row.get(cparty_col) or "").strip() if cparty_col else ""
        raw_method = str(raw_row.get(method_col) or "").strip() if method_col else ""
        raw_cat = str(raw_row.get(cat_col) or "").strip() if cat_col else ""

        try:
            if not raw_desc:
                raise ValueError("Missing description")
            tx_date = parse_csv_date(raw_date)
            signed_amount, tx_type = _extract_signed_amount_paise(raw_row, effective_map)

            dedupe_key = (tx_date[:10], signed_amount, " ".join(raw_desc.lower().split()))
            occ_idx = occurrence_counter[dedupe_key]
            occurrence_counter[dedupe_key] += 1
            ext_id = _build_external_id(account_id, tx_date, signed_amount, raw_desc, occ_idx)

            if raw_cat and raw_cat.lower() not in ("auto", "auto-detect", "uncategorized"):
                category, confidence = raw_cat, 1.0
            else:
                category, confidence = intelligent_categorize(raw_desc, raw_cparty)

            is_existing_dup = ext_id in existing_ext_ids
            row_state = "duplicate" if is_existing_dup else "new"
            counts[row_state] += 1

            parsed_rows.append({
                "row_number": idx,
                "date": tx_date,
                "description": raw_desc,
                "counterparty": raw_cparty or raw_desc[:40],
                "payment_method": raw_method or "Bank CSV",
                "amount": signed_amount,
                "tx_type": tx_type,
                "category": category,
                "confidence": round(float(confidence), 2),
                "external_id": ext_id,
                "row_state": row_state,
                "error": None,
            })
        except Exception as exc:
            counts["invalid"] += 1
            parsed_rows.append({
                "row_number": idx,
                "date": str(raw_date or ""),
                "description": raw_desc,
                "counterparty": raw_cparty,
                "payment_method": raw_method or "Bank CSV",
                "amount": 0,
                "tx_type": "invalid",
                "category": "-",
                "confidence": 0.0,
                "external_id": None,
                "row_state": "invalid",
                "error": str(exc),
            })

    if counts["total"] == 0:
        raise CSVValidationError("CSV file contains headers but no data rows")

    return {
        "file_hash": file_hash,
        "batch_already_imported": batch_already_imported,
        "existing_batch": existing_batches[0] if existing_batches else None,
        "headers": headers,
        "column_map": effective_map,
        "rows": parsed_rows,
        "counts": counts,
    }


def import_csv_transactions(
    account_id: str,
    csv_bytes: bytes,
    filename: str = "statement.csv",
    column_map: Optional[Dict[str, Optional[str]]] = None,
    idempotency_key: Optional[str] = None,
    actor: Optional[Union[Actor, str]] = "user",
) -> Dict[str, Any]:
    """
    Import validated CSV bank statement rows into the canonical `transactions` table,
    executing AI categorization, duplicate/anomaly detection, budget overrun alerts,
    balance updates, `csv_import_batches` tracking, and `audit_log` recording atomically.
    """
    act = resolve_service_actor(actor)
    require_role(act, "individual", "parent", "business_owner", "system")
    require_access_to_account(act, account_id)
    audit_actor = actor_audit_str(actor, act)
    preview = preview_csv_statement(csv_bytes, account_id, column_map=column_map, actor=act)
    file_hash = preview["file_hash"]

    if preview["batch_already_imported"]:
        prev = preview["existing_batch"]
        raise DuplicateCSVImportError(
            f"This CSV file ({prev['filename']}) was already imported on {prev['created_at']}."
        )

    new_rows = [r for r in preview["rows"] if r["row_state"] == "new"]
    # Sort chronologically; within same second, credits precede debits to avoid false overdrafts
    new_rows.sort(key=lambda r: (r["date"], 0 if r["amount"] > 0 else 1, r["row_number"]))

    with transaction() as conn:
        cached = get_idempotent_result(conn, idempotency_key, "transaction_tracker.import_csv")
        if cached is not None:
            return cached

        dup_batch = conn.execute(
            "SELECT id, filename, created_at FROM csv_import_batches WHERE account_id = ? AND file_hash = ?",
            (account_id, file_hash),
        ).fetchone()
        if dup_batch:
            raise DuplicateCSVImportError(
                f"This CSV file ({dup_batch['filename']}) was already imported on {dup_batch['created_at']}."
            )

        locked = lock_accounts(conn, [account_id])
        acc = locked[0] if locked else None
        if not acc:
            raise ValueError(f"Account not found: {account_id}")

        running_balance = int(acc["balance"])
        imported_ids: List[str] = []
        flagged_ids: List[str] = []
        suspicious_ids: List[str] = []
        skipped_overdraft: List[Dict[str, Any]] = []
        alerts_created = 0

        for row in new_rows:
            signed_amt = int(row["amount"])
            tx_id = f"TX-CSV-{uuid.uuid4().hex[:8].upper()}"
            now_iso = datetime.now().isoformat()

            # Refresh learned rules inside active write connection
            category, confidence = intelligent_categorize(row["description"], row["counterparty"], conn=conn)
            if row["category"] and row["category"] != "-" and row["confidence"] == 1.0:
                category = row["category"]

            candidate_tx = {
                "id": tx_id,
                "account_id": account_id,
                "date": row["date"],
                "description": row["description"],
                "amount": signed_amt,
                "category": category,
                "type": row["tx_type"],
                "status": "completed",
                "counterparty": row["counterparty"],
                "payment_method": row["payment_method"],
            }
            flags = evaluate_pre_insert_flags(conn, account_id, candidate_tx)
            tx_status = "flagged" if flags["is_duplicate"] else "completed"
            candidate_tx["status"] = tx_status

            if tx_status == "completed" and signed_amt < 0 and (running_balance + signed_amt) < 0:
                skipped_overdraft.append({
                    "row_number": row["row_number"],
                    "description": row["description"],
                    "amount": signed_amt,
                    "reason": "Insufficient account balance for debit row",
                })
                continue

            conn.execute(
                """INSERT INTO transactions
                   (id, account_id, date, description, amount, category, type, status,
                    counterparty, payment_method, is_suspicious, is_duplicate,
                    approval_id, idempotency_key, reversal_of, source, external_id, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, NULL, 'csv', ?, ?)""",
                (
                    tx_id,
                    account_id,
                    row["date"],
                    row["description"],
                    signed_amt,
                    category,
                    row["tx_type"],
                    tx_status,
                    row["counterparty"],
                    row["payment_method"],
                    flags["is_suspicious"],
                    flags["is_duplicate"],
                    row["external_id"],
                    now_iso,
                ),
            )

            if tx_status == "completed":
                running_balance += signed_amt
                conn.execute(
                    "UPDATE accounts SET balance = balance + ? WHERE id = ?",
                    (signed_amt, account_id),
                )
            else:
                flagged_ids.append(tx_id)

            if flags["is_suspicious"]:
                suspicious_ids.append(tx_id)

            emitted = emit_post_insert_alerts(conn, account_id, candidate_tx, flags)
            alerts_created += len(emitted)
            imported_ids.append(tx_id)

        batch_id = f"CSV-{uuid.uuid4().hex[:8].upper()}"
        created_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        conn.execute(
            """INSERT INTO csv_import_batches
               (id, account_id, filename, file_hash, total_rows, imported_count,
                duplicate_count, invalid_count, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                batch_id,
                account_id,
                filename[:180],
                file_hash,
                preview["counts"]["total"],
                len(imported_ids),
                preview["counts"]["duplicate"],
                preview["counts"]["invalid"] + len(skipped_overdraft),
                created_at,
            ),
        )

        result = {
            "batch_id": batch_id,
            "filename": filename,
            "file_hash": file_hash,
            "rows_total": preview["counts"]["total"],
            "rows_imported": len(imported_ids),
            "rows_skipped_duplicate": preview["counts"]["duplicate"],
            "rows_invalid": preview["counts"]["invalid"],
            "rows_skipped_overdraft": len(skipped_overdraft),
            "skipped_overdraft": skipped_overdraft,
            "imported_ids": imported_ids,
            "flagged_duplicate_ids": flagged_ids,
            "suspicious_ids": suspicious_ids,
            "alerts_created": alerts_created,
            "new_balance": running_balance,
        }

        log_audit(
            conn,
            actor=audit_actor,
            action="import_csv_statement",
            entity="csv_import_batch",
            entity_id=batch_id,
            details={
                "account_id": account_id,
                "filename": filename,
                "file_hash": file_hash,
                "rows_imported": len(imported_ids),
                "rows_skipped_duplicate": preview["counts"]["duplicate"],
                "rows_invalid": preview["counts"]["invalid"],
            },
        )
        save_idempotent_result(conn, idempotency_key, "transaction_tracker.import_csv", result)
        return result


def get_csv_import_batches(
    account_id: Optional[str] = None,
    limit: int = 50,
    actor: Optional[Actor] = None,
) -> List[Dict[str, Any]]:
    """Return CSV import audit history ordered newest first."""
    act = resolve_service_actor(actor)
    if account_id:
        require_access_to_account(act, account_id)
        return execute_query(
            """SELECT * FROM csv_import_batches
               WHERE account_id = ?
               ORDER BY created_at DESC LIMIT ?""",
            (account_id, limit),
        )
    if act.role != "system" and not act.user_id.startswith("LEGACY-PIN"):
        allowed = list(get_accessible_account_ids(act))
        if not allowed:
            return []
        placeholders = ", ".join(["?"] * len(allowed))
        return execute_query(
            f"SELECT * FROM csv_import_batches WHERE account_id IN ({placeholders}) ORDER BY created_at DESC LIMIT ?",
            (*allowed, limit),
        )
    return execute_query(
        "SELECT * FROM csv_import_batches ORDER BY created_at DESC LIMIT ?",
        (limit,),
    )


def query_transactions(
    account_id: Optional[str] = None,
    search: str = "",
    category: Optional[str] = None,
    tx_type: Optional[str] = None,
    status: Optional[str] = None,
    source: Optional[str] = None,
    month_year: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    limit: int = 500,
    actor: Optional[Actor] = None,
) -> List[Dict[str, Any]]:
    """Query the canonical `transactions` table with parameterized filters."""
    act = resolve_service_actor(actor)
    clauses: List[str] = []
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
    if search and search.strip():
        like = f"%{search.strip()}%"
        clauses.append("(description LIKE ? OR counterparty LIKE ? OR category LIKE ? OR id LIKE ?)")
        params.extend([like, like, like, like])
    if category and category != "All":
        clauses.append("category = ?")
        params.append(category)
    if tx_type and tx_type != "All":
        clauses.append("type = ?")
        params.append(tx_type)
    if status and status != "All":
        clauses.append("status = ?")
        params.append(status)
    if source and source != "All":
        clauses.append("COALESCE(source, 'manual') = ?")
        params.append(source)
    if month_year and month_year != "All":
        clauses.append("substr(date, 1, 7) = ?")
        params.append(month_year)
    if date_from:
        clauses.append("substr(date, 1, 10) >= ?")
        params.append(date_from)
    if date_to:
        clauses.append("substr(date, 1, 10) <= ?")
        params.append(date_to)

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(int(limit))
    return execute_query(
        f"SELECT * FROM transactions {where_sql} ORDER BY date DESC, created_at DESC LIMIT ?",
        tuple(params),
    )


def get_monthly_summaries(
    account_id: Optional[str] = None,
    actor: Optional[Actor] = None,
) -> List[Dict[str, Any]]:
    """
    Aggregate completed non-opening/non-reversal transactions into monthly
    income, expense, net, and count totals (all monetary values integer paise).
    """
    act = resolve_service_actor(actor)
    params: List[Any] = []
    if account_id:
        require_access_to_account(act, account_id)
        account_filter = "AND account_id = ?"
        params.append(account_id)
    elif act.role != "system" and not act.user_id.startswith("LEGACY-PIN"):
        allowed = list(get_accessible_account_ids(act))
        if not allowed:
            return []
        placeholders = ", ".join(["?"] * len(allowed))
        account_filter = f"AND account_id IN ({placeholders})"
        params.extend(allowed)
    else:
        account_filter = ""
    rows = execute_query(
        f"""SELECT substr(date, 1, 7) AS month_year,
                   COALESCE(SUM(CASE WHEN amount > 0 THEN amount ELSE 0 END), 0) AS income,
                   COALESCE(SUM(CASE WHEN amount < 0 THEN -amount ELSE 0 END), 0) AS expense,
                   COALESCE(SUM(amount), 0) AS net,
                   COUNT(*) AS tx_count
            FROM transactions
            WHERE status = 'completed'
              AND type NOT IN ('opening', 'reversal')
              {account_filter}
            GROUP BY substr(date, 1, 7)
            ORDER BY month_year ASC""",
        tuple(params),
    )
    return [
        {
            "month_year": r["month_year"],
            "income": int(r["income"]),
            "expense": int(r["expense"]),
            "net": int(r["net"]),
            "tx_count": int(r["tx_count"]),
        }
        for r in rows
    ]


def get_ai_transaction_insights(
    account_id: str,
    actor: Optional[Actor] = None,
) -> Dict[str, Any]:
    """
    Run existing FinSphere AI analytics over all transactions (including CSV imports)
    for `account_id`: spending patterns, duplicates, anomalies, budget impact,
    next-month expense projection, and personalized recommendations.
    """
    act = resolve_service_actor(actor)
    require_access_to_account(act, account_id)
    acc_rows = execute_query("SELECT * FROM accounts WHERE id = ?", (account_id,))
    if not acc_rows:
        raise ValueError(f"Account not found: {account_id}")
    acc = acc_rows[0]

    all_txs = query_transactions(account_id=account_id, limit=500, actor=act)
    analysis_txs = [
        t for t in all_txs
        if t.get("status") in ("completed", "flagged") and t.get("type") not in ("opening", "reversal")
    ]
    completed_txs = [t for t in analysis_txs if t.get("status") == "completed"]

    patterns = analyze_spending_patterns(completed_txs)
    duplicates = detect_duplicates(analysis_txs, hours_window=48)
    anomalies = detect_anomalies(completed_txs)
    monthly = get_monthly_summaries(account_id, actor=act)

    total_income = sum(int(t["amount"]) for t in completed_txs if int(t["amount"]) > 0)
    total_expense = sum(abs(int(t["amount"])) for t in completed_txs if int(t["amount"]) < 0)
    category_spending = {
        cat: int(info["total"])
        for cat, info in patterns["category_breakdown"].items()
    }

    recommendations = generate_financial_recommendations(
        income=total_income,
        expenses=total_expense,
        category_spending=category_spending,
        savings_current=int(acc["balance"]),
    )

    # Budget impact for current/latest month present in budgets or transactions
    latest_month = monthly[-1]["month_year"] if monthly else datetime.now().strftime("%Y-%m")
    budgets = get_budgets(account_id, month_year=latest_month, actor=act)
    if not budgets:
        budgets = get_budgets(account_id, actor=act)

    budget_impacts: List[Dict[str, Any]] = []
    for b in budgets:
        alloc = int(b["allocated_amount"])
        spent = int(b["spent_amount"])
        pct = round((spent / alloc * 100.0), 1) if alloc > 0 else 0.0
        remaining = max(0, alloc - spent)
        state = "exceeded" if spent >= alloc else ("warning" if pct >= 80.0 else "healthy")
        budget_impacts.append({
            "category": b["category"],
            "month_year": b["month_year"],
            "allocated": alloc,
            "spent": spent,
            "remaining": remaining,
            "utilization_pct": pct,
            "state": state,
        })

    # Monthly expense prediction combining monthly average & AI 30-day cash-flow trend
    daily_net_map: Dict[str, int] = defaultdict(int)
    for t in completed_txs:
        daily_net_map[t["date"][:10]] += int(t["amount"])
    daily_flows = sorted(daily_net_map.items())

    forecast_30d = []
    predicted_30d_net = 0
    if daily_flows:
        forecast_30d = forecast_cash_flow(
            historical_daily_flows=daily_flows,
            current_balance=int(acc["balance"]),
            days_ahead=30,
        )
        predicted_30d_net = sum(int(f["projected_daily_flow"]) for f in forecast_30d)

    recent_months = monthly[-3:]
    predicted_next_month_expense = (
        int(round(sum(m["expense"] for m in recent_months) / len(recent_months)))
        if recent_months
        else 0
    )

    active_alerts = execute_query(
        """SELECT * FROM ai_alerts
           WHERE account_id = ? AND status = 'active'
           ORDER BY created_at DESC""",
        (account_id,),
    )

    return {
        "account": acc,
        "total_income": total_income,
        "total_expense": total_expense,
        "net_flow": total_income - total_expense,
        "tx_count": len(completed_txs),
        "patterns": patterns,
        "duplicates": duplicates,
        "anomalies": anomalies,
        "monthly_summaries": monthly,
        "budget_impacts": budget_impacts,
        "predicted_next_month_expense": predicted_next_month_expense,
        "predicted_30d_net_flow": predicted_30d_net,
        "forecast_30d": forecast_30d,
        "recommendations": recommendations,
        "active_alerts": active_alerts,
    }
