"""
FinSphere AI - Domain Entity Models
Provides strong typing and data structures for Financial Entities.
All monetary fields are integer paise (1 INR = 100 paise).
"""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional


@dataclass
class Account:
    id: str
    name: str
    account_type: str  # 'personal', 'family_parent', 'family_teen', 'business'
    balance: int
    currency: str = "INR"
    monthly_allowance: int = 0
    spending_limit: int = 0
    daily_limit: int = 0
    monthly_limit: int = 0
    last_disbursed_month: Optional[str] = None
    created_at: str = field(default_factory=lambda: datetime.now().isoformat())


@dataclass
class Transaction:
    id: str
    account_id: str
    date: str
    description: str
    amount: int  # Paise: positive = credit, negative = debit
    category: str
    type: str  # 'income', 'expense', 'transfer', 'opening', 'reversal'
    status: str = "completed"  # 'completed', 'pending_approval', 'rejected', 'flagged'
    counterparty: str = ""
    merchant: str = ""
    payment_method: str = "UPI"
    is_suspicious: int = 0
    is_duplicate: int = 0
    approval_id: Optional[str] = None
    idempotency_key: Optional[str] = None
    reversal_of: Optional[str] = None
    source: str = "manual"
    external_id: Optional[str] = None
    created_at: str = field(default_factory=lambda: datetime.now().isoformat())


@dataclass
class Budget:
    id: str
    account_id: str
    category: str
    month_year: str  # 'YYYY-MM'
    allocated_amount: int
    spent_amount: int = 0


@dataclass
class SavingsGoal:
    id: str
    account_id: str
    title: str
    target_amount: int
    current_amount: int
    target_date: str
    category: str = "General"
    status: str = "active"


@dataclass
class FamilyApproval:
    id: str
    teen_account_id: str
    parent_account_id: str
    amount: int
    description: str
    category: str
    merchant: str = ""
    status: str = "pending"  # 'pending', 'approved', 'rejected', 'expired'
    requested_at: str = field(default_factory=lambda: datetime.now().isoformat())
    expires_at: Optional[str] = None
    reviewed_at: Optional[str] = None
    parent_notes: str = ""
    limit_reason: str = ""
    linked_tx_id: Optional[str] = None


@dataclass
class BusinessInvoice:
    id: str
    account_id: str
    invoice_number: str
    client_name: str
    amount: int
    due_date: str
    issue_date: str
    status: str = "pending"  # 'paid', 'pending', 'overdue'
    type: str = "receivable"  # 'receivable' (incoming), 'payable' (outgoing bill)
    description: str = ""


@dataclass
class BusinessInventory:
    id: str
    account_id: str
    item_name: str
    category: str
    quantity: int
    unit_cost: int
    reorder_level: int = 10
    last_restocked: str = field(default_factory=lambda: datetime.now().strftime("%Y-%m-%d"))


@dataclass
class AIAlert:
    id: str
    account_id: str
    alert_type: str  # 'duplicate', 'suspicious_activity', 'budget_overrun', 'cash_flow_warning', 'saving_tip'
    severity: str    # 'low', 'medium', 'high', 'critical'
    title: str
    message: str
    related_id: str = ""
    created_at: str = field(default_factory=lambda: datetime.now().isoformat())
    status: str = "active"  # 'active', 'dismissed', 'resolved'


@dataclass
class UPIPayment:
    id: str
    account_id: str
    reference_id: str
    recipient_name: str
    recipient_upi_id: str
    amount: int
    currency: str = "INR"
    description: str = ""
    preferred_app: str = "Default UPI Intent (Any App)"
    upi_uri: str = ""
    status: str = "PENDING"
    psp_provider: str = "Unverified Intent (No PSP)"
    created_at: str = field(default_factory=lambda: datetime.now().isoformat())
    updated_at: str = field(default_factory=lambda: datetime.now().isoformat())
