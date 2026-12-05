"""
FinSphere AI - Small Business Finance Module
Provides atomic small business financial controls:
- Sales & revenue tracking (with intelligence pipeline)
- Inventory expenses, unit economics & reorder level management
- Pending payments (Receivables & Payables) with automatic overdue marking
- Cash-flow monitoring, scheduled invoice forecasting & shortfall detection
All monetary values are integer paise (1 INR = 100 paise).
"""

from collections import defaultdict
from datetime import datetime
from typing import Any, Dict, List, Optional, Union
import uuid

from finsphere.database.db import (
    execute_query,
    get_idempotent_result,
    lock_accounts,
    log_audit,
    save_idempotent_result,
    transaction,
)
from finsphere.exceptions import InsufficientFunds
from finsphere.modules.ai_engine import detect_shortfall, forecast_cash_flow
from finsphere.modules.auth import (
    Actor,
    actor_audit_str,
    require_access_to_account,
    require_role,
    resolve_service_actor,
)
from finsphere.modules.pipeline import emit_post_insert_alerts, evaluate_pre_insert_flags


def _require_business_access(actor: Optional[Union[Actor, str]], account_id: str) -> Actor:
    act = resolve_service_actor(actor)
    if act.user_id != "LEGACY-PIN-PARENT":
        require_role(act, "business_owner", "system")
    require_access_to_account(act, account_id)
    return act


def get_business_account(
    account_id: str = "ACC-BIZ-01",
    actor: Optional[Actor] = None,
) -> Optional[Dict[str, Any]]:
    _require_business_access(actor, account_id)
    rows = execute_query("SELECT * FROM accounts WHERE id = ?", (account_id,))
    return rows[0] if rows else None


def get_business_transactions(
    account_id: str = "ACC-BIZ-01",
    limit: int = 100,
    actor: Optional[Actor] = None,
) -> List[Dict[str, Any]]:
    _require_business_access(actor, account_id)
    return execute_query(
        "SELECT * FROM transactions WHERE account_id = ? ORDER BY date DESC LIMIT ?",
        (account_id, limit),
    )


def record_sale(
    account_id: str,
    client_name: str,
    amount: int,
    description: str,
    category: str = "Client Revenue",
    payment_method: str = "Bank Transfer",
    idempotency_key: Optional[str] = None,
    actor: Optional[Union[Actor, str]] = None,
) -> str:
    act = _require_business_access(actor, account_id)
    audit_actor = actor_audit_str(actor, act)
    amount_paise = int(amount)
    if amount_paise <= 0:
        raise ValueError("Sale amount must be positive paise")

    with transaction() as conn:
        cached = get_idempotent_result(conn, idempotency_key, "business.record_sale")
        if cached is not None:
            return cached

        locked = lock_accounts(conn, [account_id])
        acc = locked[0] if locked else None
        if not acc:
            raise ValueError(f"Account not found: {account_id}")

        tx_id = f"TX-BIZ-{uuid.uuid4().hex[:6].upper()}"
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        now_iso = datetime.now().isoformat()

        candidate_tx = {
            "id": tx_id,
            "account_id": account_id,
            "date": now_str,
            "description": description,
            "amount": amount_paise,
            "category": category,
            "type": "income",
            "status": "completed",
            "counterparty": client_name,
            "payment_method": payment_method,
        }
        flags = evaluate_pre_insert_flags(conn, account_id, candidate_tx)

        conn.execute(
            """INSERT INTO transactions
               (id, account_id, date, description, amount, category, type, status,
                counterparty, payment_method, is_suspicious, is_duplicate,
                approval_id, idempotency_key, reversal_of, created_at)
               VALUES (?, ?, ?, ?, ?, ?, 'income', 'completed', ?, ?, ?, ?, NULL, ?, NULL, ?)""",
            (
                tx_id,
                account_id,
                now_str,
                description,
                amount_paise,
                category,
                client_name,
                payment_method,
                flags["is_suspicious"],
                flags["is_duplicate"],
                idempotency_key,
                now_iso,
            ),
        )
        conn.execute("UPDATE accounts SET balance = balance + ? WHERE id = ?", (amount_paise, account_id))
        emit_post_insert_alerts(conn, account_id, candidate_tx, flags)

        log_audit(
            conn,
            actor=audit_actor,
            action="record_sale",
            entity="transaction",
            entity_id=tx_id,
            details={"account_id": account_id, "client_name": client_name, "amount": amount_paise},
        )
        save_idempotent_result(conn, idempotency_key, "business.record_sale", tx_id)
        return tx_id


def record_inventory_expense(
    account_id: str,
    item_name: str,
    category: str,
    quantity: int,
    unit_cost: int,
    supplier_name: str,
    idempotency_key: Optional[str] = None,
    actor: Optional[Union[Actor, str]] = None,
) -> str:
    """Atomically records an inventory purchase (paise), updates stock, and debits account."""
    act = _require_business_access(actor, account_id)
    audit_actor = actor_audit_str(actor, act)
    qty = int(quantity)
    unit_paise = int(unit_cost)
    if qty <= 0 or unit_paise <= 0:
        raise ValueError("Quantity and unit_cost must be positive")
    total_cost = qty * unit_paise

    now_date = datetime.now().strftime("%Y-%m-%d")
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    now_iso = datetime.now().isoformat()

    with transaction() as conn:
        cached = get_idempotent_result(conn, idempotency_key, "business.record_inventory_expense")
        if cached is not None:
            return cached

        locked = lock_accounts(conn, [account_id])
        acc = locked[0] if locked else None
        if not acc:
            raise ValueError(f"Account not found: {account_id}")
        if acc["balance"] < total_cost:
            raise InsufficientFunds(
                f"Insufficient balance in {account_id}: balance={acc['balance']} paise, requested={total_cost} paise"
            )

        tx_id = f"TX-INV-{uuid.uuid4().hex[:6].upper()}"
        desc = f"Restocked {qty}x {item_name}"
        candidate_tx = {
            "id": tx_id,
            "account_id": account_id,
            "date": now_str,
            "description": desc,
            "amount": -total_cost,
            "category": "Inventory",
            "type": "expense",
            "status": "completed",
            "counterparty": supplier_name,
            "payment_method": "Bank Transfer",
        }
        flags = evaluate_pre_insert_flags(conn, account_id, candidate_tx)
        tx_status = "flagged" if flags["is_duplicate"] else "completed"
        candidate_tx["status"] = tx_status

        inv_id = None
        if tx_status == "completed":
            existing = conn.execute(
                "SELECT id FROM business_inventory WHERE account_id = ? AND item_name = ?",
                (account_id, item_name),
            ).fetchone()
            if existing:
                inv_id = existing["id"]
                conn.execute(
                    "UPDATE business_inventory SET quantity = quantity + ?, unit_cost = ?, last_restocked = ? WHERE id = ?",
                    (qty, unit_paise, now_date, inv_id),
                )
            else:
                inv_id = f"INV-ITM-{uuid.uuid4().hex[:6].upper()}"
                conn.execute(
                    """INSERT INTO business_inventory (id, account_id, item_name, category, quantity, unit_cost, reorder_level, last_restocked)
                       VALUES (?, ?, ?, ?, ?, ?, 10, ?)""",
                    (inv_id, account_id, item_name, category, qty, unit_paise, now_date),
                )

        conn.execute(
            """INSERT INTO transactions
               (id, account_id, date, description, amount, category, type, status,
                counterparty, payment_method, is_suspicious, is_duplicate,
                approval_id, idempotency_key, reversal_of, created_at)
               VALUES (?, ?, ?, ?, ?, 'Inventory', 'expense', ?, ?, 'Bank Transfer', ?, ?, NULL, ?, NULL, ?)""",
            (
                tx_id,
                account_id,
                now_str,
                desc,
                -total_cost,
                tx_status,
                supplier_name,
                flags["is_suspicious"],
                flags["is_duplicate"],
                idempotency_key,
                now_iso,
            ),
        )
        if tx_status == "completed":
            conn.execute("UPDATE accounts SET balance = balance - ? WHERE id = ?", (total_cost, account_id))

        emit_post_insert_alerts(conn, account_id, candidate_tx, flags)

        log_audit(
            conn,
            actor=audit_actor,
            action="record_inventory_expense",
            entity="inventory",
            entity_id=inv_id or tx_id,
            details={"account_id": account_id, "item_name": item_name, "quantity": qty, "total_cost": total_cost, "tx_id": tx_id, "status": tx_status},
        )
        save_idempotent_result(conn, idempotency_key, "business.record_inventory_expense", tx_id)
        return tx_id


def get_inventory_items(
    account_id: str = "ACC-BIZ-01",
    actor: Optional[Actor] = None,
) -> List[Dict[str, Any]]:
    _require_business_access(actor, account_id)
    return execute_query(
        "SELECT * FROM business_inventory WHERE account_id = ? ORDER BY quantity ASC",
        (account_id,),
    )


def _refresh_overdue_invoices(account_id: str, as_of_date: Optional[str] = None) -> None:
    """Auto-mark past-due pending invoices as 'overdue' inside an atomic transaction."""
    today_str = (as_of_date or datetime.now().strftime("%Y-%m-%d"))[:10]
    stale = execute_query(
        "SELECT id FROM business_invoices WHERE account_id = ? AND status = 'pending' AND due_date < ?",
        (account_id, today_str),
    )
    if not stale:
        return

    with transaction() as conn:
        rows = conn.execute(
            "SELECT id, invoice_number, due_date FROM business_invoices WHERE account_id = ? AND status = 'pending' AND due_date < ?",
            (account_id, today_str),
        ).fetchall()
        if not rows:
            return
        conn.execute(
            "UPDATE business_invoices SET status = 'overdue' WHERE account_id = ? AND status = 'pending' AND due_date < ?",
            (account_id, today_str),
        )
        for row in rows:
            log_audit(
                conn,
                actor="system",
                action="auto_mark_invoice_overdue",
                entity="invoice",
                entity_id=row["id"],
                details={"invoice_number": row["invoice_number"], "due_date": row["due_date"], "as_of": today_str},
            )


def get_invoices(
    account_id: str = "ACC-BIZ-01",
    inv_type: Optional[str] = None,
    as_of_date: Optional[str] = None,
    actor: Optional[Actor] = None,
) -> List[Dict[str, Any]]:
    _require_business_access(actor, account_id)
    _refresh_overdue_invoices(account_id, as_of_date=as_of_date)
    if inv_type:
        return execute_query(
            "SELECT * FROM business_invoices WHERE account_id = ? AND type = ? ORDER BY due_date ASC",
            (account_id, inv_type),
        )
    return execute_query(
        "SELECT * FROM business_invoices WHERE account_id = ? ORDER BY due_date ASC",
        (account_id,),
    )


def create_invoice(
    account_id: str,
    invoice_number: str,
    client_name: str,
    amount: int,
    due_date: str,
    inv_type: str = "receivable",
    description: str = "",
    idempotency_key: Optional[str] = None,
    actor: Optional[Union[Actor, str]] = None,
) -> str:
    act = _require_business_access(actor, account_id)
    audit_actor = actor_audit_str(actor, act)
    amount_paise = int(amount)
    if amount_paise <= 0:
        raise ValueError("Invoice amount must be positive paise")
    if inv_type not in ("receivable", "payable"):
        raise ValueError(f"Invalid invoice type: {inv_type!r}")

    with transaction() as conn:
        cached = get_idempotent_result(conn, idempotency_key, "business.create_invoice")
        if cached is not None:
            return cached

        locked = lock_accounts(conn, [account_id])
        acc = locked[0] if locked else None
        if not acc:
            raise ValueError(f"Account not found: {account_id}")

        inv_id = f"INV-{uuid.uuid4().hex[:6].upper()}"
        issue_date = datetime.now().strftime("%Y-%m-%d")
        conn.execute(
            """INSERT INTO business_invoices (id, account_id, invoice_number, client_name, amount, due_date, issue_date, status, type, description)
               VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)""",
            (inv_id, account_id, invoice_number, client_name, amount_paise, due_date, issue_date, inv_type, description),
        )
        log_audit(
            conn,
            actor=audit_actor,
            action="create_invoice",
            entity="invoice",
            entity_id=inv_id,
            details={"account_id": account_id, "invoice_number": invoice_number, "amount": amount_paise, "type": inv_type},
        )
        save_idempotent_result(conn, idempotency_key, "business.create_invoice", inv_id)
        return inv_id


def mark_invoice_paid(
    invoice_id: str,
    idempotency_key: Optional[str] = None,
    actor: Optional[Union[Actor, str]] = None,
) -> bool:
    act = resolve_service_actor(actor)
    if act.user_id != "LEGACY-PIN-PARENT":
        require_role(act, "business_owner", "system")
    audit_actor = actor_audit_str(actor, act)
    with transaction() as conn:
        cached = get_idempotent_result(conn, idempotency_key, "business.mark_invoice_paid")
        if cached is not None:
            return cached

        inv = conn.execute("SELECT * FROM business_invoices WHERE id = ?", (invoice_id,)).fetchone()
        if not inv:
            raise ValueError(f"Invoice not found: {invoice_id}")
        require_access_to_account(act, inv["account_id"])
        if inv["status"] == "paid":
            raise ValueError(f"Invoice {invoice_id} is already paid")

        amt = int(inv["amount"])
        locked = lock_accounts(conn, [inv["account_id"]])
        acc = locked[0] if locked else None
        if not acc:
            raise ValueError(f"Account not found: {inv['account_id']}")

        if inv["type"] == "payable" and acc["balance"] < amt:
            raise InsufficientFunds(
                f"Insufficient balance in {inv['account_id']} to pay {inv['invoice_number']}: "
                f"balance={acc['balance']} paise, required={amt} paise"
            )

        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        now_iso = datetime.now().isoformat()
        conn.execute("UPDATE business_invoices SET status = 'paid' WHERE id = ?", (invoice_id,))

        if inv["type"] == "receivable":
            tx_id = f"TX-INV-PD-{uuid.uuid4().hex[:6].upper()}"
            candidate_tx = {
                "id": tx_id,
                "account_id": inv["account_id"],
                "date": now_str,
                "description": f"Payment received for {inv['invoice_number']}",
                "amount": amt,
                "category": "Client Revenue",
                "type": "income",
                "status": "completed",
                "counterparty": inv["client_name"],
                "payment_method": "Wire Transfer",
            }
            flags = evaluate_pre_insert_flags(conn, inv["account_id"], candidate_tx)
            conn.execute("UPDATE accounts SET balance = balance + ? WHERE id = ?", (amt, inv["account_id"]))
            conn.execute(
                """INSERT INTO transactions
                   (id, account_id, date, description, amount, category, type, status,
                    counterparty, payment_method, is_suspicious, is_duplicate,
                    approval_id, idempotency_key, reversal_of, created_at)
                   VALUES (?, ?, ?, ?, ?, 'Client Revenue', 'income', 'completed', ?, 'Wire Transfer', ?, ?, NULL, ?, NULL, ?)""",
                (
                    tx_id,
                    inv["account_id"],
                    now_str,
                    candidate_tx["description"],
                    amt,
                    inv["client_name"],
                    flags["is_suspicious"],
                    flags["is_duplicate"],
                    idempotency_key,
                    now_iso,
                ),
            )
            emit_post_insert_alerts(conn, inv["account_id"], candidate_tx, flags)
        else:
            tx_id = f"TX-BILL-PD-{uuid.uuid4().hex[:6].upper()}"
            candidate_tx = {
                "id": tx_id,
                "account_id": inv["account_id"],
                "date": now_str,
                "description": f"Settled invoice {inv['invoice_number']}",
                "amount": -amt,
                "category": "Operations",
                "type": "expense",
                "status": "completed",
                "counterparty": inv["client_name"],
                "payment_method": "Bank Transfer",
            }
            flags = evaluate_pre_insert_flags(conn, inv["account_id"], candidate_tx)
            conn.execute("UPDATE accounts SET balance = balance - ? WHERE id = ?", (amt, inv["account_id"]))
            conn.execute(
                """INSERT INTO transactions
                   (id, account_id, date, description, amount, category, type, status,
                    counterparty, payment_method, is_suspicious, is_duplicate,
                    approval_id, idempotency_key, reversal_of, created_at)
                   VALUES (?, ?, ?, ?, ?, 'Operations', 'expense', 'completed', ?, 'Bank Transfer', ?, ?, NULL, ?, NULL, ?)""",
                (
                    tx_id,
                    inv["account_id"],
                    now_str,
                    candidate_tx["description"],
                    -amt,
                    inv["client_name"],
                    flags["is_suspicious"],
                    flags["is_duplicate"],
                    idempotency_key,
                    now_iso,
                ),
            )
            emit_post_insert_alerts(conn, inv["account_id"], candidate_tx, flags)

        log_audit(
            conn,
            actor=audit_actor,
            action="mark_invoice_paid",
            entity="invoice",
            entity_id=invoice_id,
            details={"account_id": inv["account_id"], "type": inv["type"], "amount": amt, "tx_id": tx_id},
        )
        save_idempotent_result(conn, idempotency_key, "business.mark_invoice_paid", True)
        return True


def get_cash_flow_metrics(
    account_id: str = "ACC-BIZ-01",
    actor: Optional[Actor] = None,
) -> Dict[str, Any]:
    """Computes total revenue, expenses, receivables/payables, forecast, and shortfall (all paise)."""
    txs = get_business_transactions(account_id, limit=500, actor=actor)
    invoices = get_invoices(account_id, actor=actor)

    total_sales = sum(
        int(t["amount"])
        for t in txs
        if t["amount"] > 0 and t["status"] == "completed" and t["type"] not in ("opening", "reversal")
    )
    total_expenses = sum(
        abs(int(t["amount"]))
        for t in txs
        if t["amount"] < 0 and t["status"] == "completed" and t["type"] not in ("opening", "reversal")
    )
    net_profit = total_sales - total_expenses

    pending_receivables = sum(
        int(i["amount"]) for i in invoices if i["type"] == "receivable" and i["status"] in ("pending", "overdue")
    )
    pending_payables = sum(
        int(i["amount"]) for i in invoices if i["type"] == "payable" and i["status"] in ("pending", "overdue")
    )
    overdue_receivables = sum(
        int(i["amount"]) for i in invoices if i["type"] == "receivable" and i["status"] == "overdue"
    )

    daily_flows: Dict[str, int] = defaultdict(int)
    for t in txs:
        if t["status"] == "completed" and t["type"] not in ("opening", "reversal"):
            date_key = t["date"][:10]
            daily_flows[date_key] += int(t["amount"])

    sorted_daily = sorted(daily_flows.items(), key=lambda x: x[0])

    acc = get_business_account(account_id, actor=actor)
    curr_balance = int(acc["balance"]) if acc else 0

    unpaid_invoices = [i for i in invoices if i["status"] in ("pending", "overdue")]
    forecast_data = forecast_cash_flow(
        sorted_daily,
        curr_balance,
        days_ahead=30,
        scheduled_flows=unpaid_invoices,
        as_of_date=datetime.now().strftime("%Y-%m-%d"),
    )
    shortfall = detect_shortfall(forecast_data, unpaid_invoices)

    return {
        "current_balance": curr_balance,
        "total_sales": total_sales,
        "total_expenses": total_expenses,
        "net_profit": net_profit,
        "pending_receivables": pending_receivables,
        "pending_payables": pending_payables,
        "overdue_receivables": overdue_receivables,
        "historical_daily_flows": sorted_daily,
        "forecast_30d": forecast_data,
        "shortfall": shortfall,
    }
