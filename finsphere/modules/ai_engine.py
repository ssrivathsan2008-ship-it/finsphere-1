"""
FinSphere AI - Financial Intelligence Engine
Statistical, NLP, and heuristic financial analysis algorithms:
- Learned-rules + whole-token-first Semantic Transaction Categorizer (5+ char substring fallback)
- Time-window & Token-Similarity Duplicate Detector
- Leave-one-out Z-Score & Rule-based Anomaly/Fraud Detection
- Recurring Expense & Velocity Pattern Miner
- 50/30/20 Rule & Personalized Financial Health Advisor
- Zero-filled, Seasonality-adjusted, Receivable/Payable Cash Flow Forecaster & Shortfall Detector

All monetary inputs and outputs are integer paise (1 INR = 100 paise).
"""

import math
import re
import sqlite3
import uuid
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple, Union

from finsphere.database.db import (
    execute_query,
    get_idempotent_result,
    log_audit,
    save_idempotent_result,
    transaction,
)
from finsphere.money import fmt_inr

# --- 1. Intelligent Categorization Engine ---
CATEGORY_LEXICON = {
    "Groceries": [
        "grocery", "supermarket", "basket", "mart", "provisions", "vegetables", "fruits",
        "bigbasket", "dmart", "blinkit", "zepto", "instamart", "milk", "dairy", "spices"
    ],
    "Dining & Takeout": [
        "restaurant", "cafe", "dinner", "lunch", "breakfast", "swiggy", "zomato", "starbucks",
        "mcdonalds", "pizza", "burger", "barbeque", "kitchen", "cocktails", "bar", "bakery", "food"
    ],
    "Rent & Housing": [
        "rent", "maintenance", "landlord", "apartment", "society", "mortgage", "housing", "lease"
    ],
    "Utilities & Bills": [
        "electricity", "water", "gas", "broadband", "wifi", "internet", "dth", "recharge", "airtel", "jio"
    ],
    "Transportation": [
        "uber", "ola", "metro", "fuel", "petrol", "diesel", "parking", "toll", "fastag", "train", "flight"
    ],
    "Entertainment": [
        "netflix", "spotify", "prime", "cinema", "movie", "pvr", "inox", "hotstar", "gaming", "steam", "concert"
    ],
    "Shopping": [
        "amazon", "flipkart", "myntra", "zara", "h&m", "clothing", "apparel", "shoes", "fashion", "mall"
    ],
    "Electronics": [
        "laptop", "headset", "mouse", "keyboard", "phone", "apple", "samsung", "croma", "reliance digital", "hardware"
    ],
    "Healthcare": [
        "pharmacy", "hospital", "clinic", "doctor", "medicine", "pharmeasy", "1mg", "apollo", "dental", "gym", "cultfit"
    ],
    "Education": [
        "books", "course", "udemy", "coursera", "tuition", "school", "college", "fees", "training"
    ],
    "Investment & Trading": [
        "zerodha", "groww", "mutual fund", "stocks", "crypto", "exchange", "gold", "sip", "securities"
    ],
    "Salary": [
        "salary", "payroll", "stipend", "wages", "techcorp", "enterprise"
    ],
    "Freelance & Consulting": [
        "freelance", "consulting", "retainer", "upwork", "fiverr", "client", "contract"
    ]
}


def get_learned_rules(conn: Optional[sqlite3.Connection] = None) -> List[Dict[str, Any]]:
    """Fetch user-corrected categorization rules ordered by specificity (longest pattern first)."""
    query = "SELECT * FROM learned_rules ORDER BY LENGTH(pattern) DESC, created_at DESC"
    try:
        if conn is not None:
            return [dict(r) for r in conn.execute(query).fetchall()]
        return execute_query(query)
    except Exception:
        return []


def learn_categorization_rule(
    pattern: str,
    category: str,
    match_type: str = "merchant",
    idempotency_key: Optional[str] = None,
    actor: Optional[Union[Any, str]] = "user",
) -> str:
    """Persist a user correction rule (merchant/keyword -> category) in learned_rules."""
    from finsphere.modules.auth import Actor, actor_audit_str, resolve_service_actor

    act = resolve_service_actor(actor) if isinstance(actor, Actor) else None
    audit_actor = actor_audit_str(actor, act)
    cleaned = pattern.strip().lower()
    if not cleaned:
        raise ValueError("Pattern cannot be empty")
    if not category or not category.strip():
        raise ValueError("Category cannot be empty")

    with transaction() as conn:
        cached = get_idempotent_result(conn, idempotency_key, "ai.learn_categorization_rule")
        if cached is not None:
            return cached

        rule_id = f"RULE-{uuid.uuid4().hex[:6].upper()}"
        now_iso = datetime.now().isoformat()
        conn.execute(
            """INSERT INTO learned_rules (id, pattern, category, match_type, created_at)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(pattern)
               DO UPDATE SET category = excluded.category, match_type = excluded.match_type""",
            (rule_id, cleaned, category.strip(), match_type, now_iso),
        )
        row = conn.execute("SELECT id FROM learned_rules WHERE pattern = ?", (cleaned,)).fetchone()
        actual_id = row["id"]

        log_audit(
            conn,
            actor=audit_actor,
            action="learn_categorization_rule",
            entity="learned_rule",
            entity_id=actual_id,
            details={"pattern": cleaned, "category": category.strip(), "match_type": match_type},
        )
        save_idempotent_result(conn, idempotency_key, "ai.learn_categorization_rule", actual_id)
        return actual_id


def _match_whole_phrase(phrase: str, text: str, tokens: set) -> bool:
    if " " in phrase or "&" in phrase:
        return bool(re.search(rf"(?<!\w){re.escape(phrase)}(?!\w)", text))
    return phrase in tokens


def intelligent_categorize(
    description: str,
    counterparty: str = "",
    conn: Optional[sqlite3.Connection] = None,
) -> Tuple[str, float]:
    """
    Classifies a transaction using:
    1. Learned rules from user corrections (checked first).
    2. Whole-token / whole-phrase matches against CATEGORY_LEXICON.
    3. Substring fallback ONLY for lexicon keywords of 5+ characters.
    Returns (category, confidence_score [0.0 - 1.0]).
    """
    desc_clean = (description or "").lower().strip()
    cparty_clean = (counterparty or "").lower().strip()
    text = f"{desc_clean} {cparty_clean}".strip()
    tokens = set(re.findall(r"\b[a-z0-9_]+\b", text))

    # 1. Learned rules checked first
    for rule in get_learned_rules(conn=conn):
        pat = rule["pattern"].lower().strip()
        if not pat:
            continue
        if (
            pat == desc_clean
            or (cparty_clean and pat == cparty_clean)
            or _match_whole_phrase(pat, text, tokens)
            or (len(pat) >= 5 and pat in text)
        ):
            return rule["category"], 0.99

    # 2. Whole-token match first, then 5+ character substring fallback
    best_category = "Miscellaneous"
    best_score = 0.0

    for category, keywords in CATEGORY_LEXICON.items():
        whole_matches = 0
        sub_matches = 0
        for kw in keywords:
            if _match_whole_phrase(kw, text, tokens):
                whole_matches += 1
            elif len(kw) >= 5 and (any(kw in token for token in tokens) or kw in text):
                sub_matches += 1

        effective_matches = whole_matches + (0.7 * sub_matches)
        if effective_matches > 0:
            score = min(1.0, 0.45 + (effective_matches * 0.25))
            if score > best_score:
                best_score = score
                best_category = category

    if best_score == 0.0:
        return "Miscellaneous", 0.30

    return best_category, round(best_score, 2)


def _parse_tx_dt(date_str: str) -> datetime:
    if " " in date_str:
        return datetime.strptime(date_str[:19], "%Y-%m-%d %H:%M:%S")
    return datetime.strptime(date_str[:10], "%Y-%m-%d")


# --- 2. Duplicate Transaction Detector ---
def detect_duplicates(transactions: List[Dict[str, Any]], hours_window: int = 48) -> List[Dict[str, Any]]:
    """
    Identifies potential duplicate charges based on same account, matching amount (paise),
    text similarity, and occurrence within a specified time window.
    """
    duplicates = []
    eligible = [
        t for t in transactions
        if t.get("status") not in ("rejected", "reversed") and t.get("type") != "reversal"
    ]
    n = len(eligible)
    sorted_txs = sorted(eligible, key=lambda x: _parse_tx_dt(x["date"]))

    for i in range(n):
        tx1 = sorted_txs[i]
        t1_date = _parse_tx_dt(tx1["date"])

        for j in range(i + 1, n):
            tx2 = sorted_txs[j]
            t2_date = _parse_tx_dt(tx2["date"])

            time_diff = (t2_date - t1_date).total_seconds() / 3600.0
            if time_diff > hours_window:
                break

            if tx1["amount"] < 0 and tx2["amount"] < 0 and abs(tx1["amount"]) == abs(tx2["amount"]):
                words1 = set(re.findall(r"\w+", tx1["description"].lower()))
                words2 = set(re.findall(r"\w+", tx2["description"].lower()))
                overlap = len(words1 & words2)
                union = len(words1 | words2)
                jaccard = overlap / union if union > 0 else 0

                cparty1 = (tx1.get("counterparty") or "").strip().lower()
                cparty2 = (tx2.get("counterparty") or "").strip().lower()
                same_cparty = bool(cparty1 and cparty1 == cparty2)

                if jaccard >= 0.5 or same_cparty:
                    confidence = round(min(0.99, 0.6 + (0.35 * jaccard)), 2)
                    abs_amt = abs(int(tx1["amount"]))
                    duplicates.append({
                        "original_tx": tx1,
                        "duplicate_tx": tx2,
                        "time_difference_hours": round(time_diff, 1),
                        "amount": abs_amt,
                        "confidence": confidence,
                        "reason": f"Identical amount of {fmt_inr(abs_amt)} within {round(time_diff, 1)} hrs for '{tx1['description']}'",
                    })

    return duplicates


# --- 3. Suspicious Transaction / Anomaly Detector ---
def detect_anomalies(transactions: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    Statistical outlier detection using Leave-One-Out Z-Score & heuristic rules:
    - Leave-one-out Z-Score >= 2.0 / 3.0 so an extreme outlier never masks itself.
    - Off-peak nocturnal hours (01:00 AM - 05:00 AM) high-value transactions.
    - High-risk counterparty / keyword heuristics.
    """
    expense_txs = [
        t for t in transactions
        if int(t["amount"]) < 0 and t.get("status") != "rejected" and t.get("type") not in ("opening", "reversal")
    ]
    if len(expense_txs) < 5:
        return []

    amounts = [abs(int(t["amount"])) for t in expense_txs]
    anomalies = []
    high_risk_keywords = ["crypto", "wire", "offshore", "gambling", "casino", "unknown", "p2p"]

    for idx, tx in enumerate(expense_txs):
        amt = amounts[idx]
        others = amounts[:idx] + amounts[idx + 1:]
        loo_mean = sum(others) / len(others)
        loo_var = sum((x - loo_mean) ** 2 for x in others) / max(1, len(others) - 1)
        loo_std = math.sqrt(loo_var)

        if loo_std > 0:
            z_score = (amt - loo_mean) / loo_std
        elif amt > loo_mean:
            # Zero variance baseline: scale relative to baseline mean so spikes still trigger
            z_score = (amt - loo_mean) / max(1.0, loo_mean * 0.1)
        else:
            z_score = 0.0

        is_anomaly = False
        reasons = []
        severity = "low"

        if z_score >= 3.0:
            is_anomaly = True
            severity = "critical"
            ratio = (amt / loo_mean) if loo_mean > 0 else 0.0
            reasons.append(f"Statistically extreme amount (Z-Score: {z_score:.2f}, {ratio:.1f}x baseline expense)")
        elif z_score >= 2.0:
            is_anomaly = True
            severity = "high"
            reasons.append(f"Substantially higher than typical expenses (Z-Score: {z_score:.2f})")

        try:
            tx_dt = datetime.strptime(tx["date"][:19], "%Y-%m-%d %H:%M:%S")
            if 1 <= tx_dt.hour <= 5 and amt > (loo_mean * 0.8):
                is_anomaly = True
                reasons.append(f"Unusual high-value transaction time ({tx_dt.strftime('%I:%M %p')})")
                if severity == "low":
                    severity = "medium"
        except Exception:
            pass

        desc_lower = f"{tx['description']} {tx.get('counterparty', '')}".lower()
        matched_flags = [kw for kw in high_risk_keywords if kw in desc_lower]
        if matched_flags:
            is_anomaly = True
            reasons.append(f"High-risk flags detected: {', '.join(matched_flags)}")
            severity = "critical" if amt > loo_mean else "high"

        if is_anomaly:
            anomalies.append({
                "transaction": tx,
                "amount": amt,
                "z_score": round(z_score, 2),
                "severity": severity,
                "reasons": reasons,
            })

    return sorted(anomalies, key=lambda x: (x["severity"] == "critical", x["amount"]), reverse=True)


# --- 4. Spending Pattern & Subscription Miner ---
def analyze_spending_patterns(transactions: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Mines recurring subscriptions, category concentrations, and day-of-week trends.
    All monetary totals are integer paise.
    """
    category_totals: Dict[str, int] = defaultdict(int)
    weekday_totals: Dict[str, int] = defaultdict(int)
    counterparty_txs = defaultdict(list)
    total_expense = 0

    for tx in transactions:
        if tx["amount"] < 0 and tx["status"] != "rejected" and tx.get("type") not in ("opening", "reversal"):
            amt = abs(int(tx["amount"]))
            cat = tx.get("category", "Other")
            category_totals[cat] += amt
            total_expense += amt

            try:
                dt = datetime.strptime(tx["date"][:10], "%Y-%m-%d")
                weekday = dt.strftime("%A")
                weekday_totals[weekday] += amt
            except Exception:
                pass

            cparty = tx.get("counterparty") or tx.get("description", "")
            counterparty_txs[cparty.strip()].append((tx["date"], amt))

    subscriptions = []
    for cparty, occurrences in counterparty_txs.items():
        if len(occurrences) >= 2:
            amt_groups = defaultdict(list)
            for d, a in occurrences:
                amt_groups[a].append(d)

            for amt, dates in amt_groups.items():
                if len(dates) >= 2:
                    subscriptions.append({
                        "merchant": cparty,
                        "amount": amt,
                        "occurrences_count": len(dates),
                        "estimated_monthly_cost": amt,
                    })

    category_breakdown = {}
    for cat, amt in category_totals.items():
        pct = (amt / total_expense * 100) if total_expense > 0 else 0
        category_breakdown[cat] = {
            "total": amt,
            "percentage": round(pct, 1),
        }

    return {
        "total_expense": total_expense,
        "category_breakdown": category_breakdown,
        "subscriptions": subscriptions,
        "weekday_spending": dict(weekday_totals),
    }


# --- 5. Personalized Financial Recommendations (50/30/20 & Health Score) ---
def generate_financial_recommendations(
    income: int,
    expenses: int,
    category_spending: Dict[str, int],
    savings_current: int,
) -> List[Dict[str, Any]]:
    """
    Generates actionable, tailored recommendations based on the 50/30/20 financial rule,
    savings cushion ratio, and overspending hotspots. Inputs are integer paise.
    """
    recommendations = []

    if income <= 0:
        return recommendations

    savings_rate = ((income - expenses) / income) * 100 if income > 0 else 0

    if savings_rate < 20.0:
        gap = int(round((income * 0.20) - max(0, income - expenses)))
        recommendations.append({
            "type": "savings_boost",
            "priority": "High",
            "title": "Savings Rate Below Target (50/30/20 Rule)",
            "message": (
                f"Your current savings rate is {savings_rate:.1f}%. Aim for at least 20% "
                f"({fmt_inr(int(round(income * 0.20)), decimals=0)}). "
                f"Redirecting {fmt_inr(gap, decimals=0)} this month will restore optimal balance."
            ),
            "impact": "Builds long-term financial stability",
        })
    else:
        recommendations.append({
            "type": "savings_positive",
            "priority": "Low",
            "title": "Strong Savings Discipline",
            "message": f"Great job! You are saving {savings_rate:.1f}% of your monthly income, exceeding the standard 20% benchmark.",
            "impact": "Accelerates financial freedom goals",
        })

    wants_categories = ["Dining & Takeout", "Entertainment", "Shopping"]
    wants_spend = sum(int(category_spending.get(c, 0)) for c in wants_categories)
    wants_pct = (wants_spend / income) * 100 if income > 0 else 0

    if wants_pct > 30.0:
        excess = int(round(wants_spend - (income * 0.30)))
        top_want = max(wants_categories, key=lambda c: category_spending.get(c, 0))
        recommendations.append({
            "type": "discretionary_trim",
            "priority": "Medium",
            "title": f"Discretionary Spending High ({wants_pct:.1f}% of Income)",
            "message": (
                f"Discretionary expenses ('Wants') consume {wants_pct:.1f}% of income against the 30% guideline. "
                f"Trimming {fmt_inr(excess, decimals=0)} particularly in '{top_want}' will free up vital cash."
            ),
            "impact": f"Save up to {fmt_inr(excess, decimals=0)} monthly",
        })

    months_covered = savings_current / expenses if expenses > 0 else 6.0
    if months_covered < 3.0:
        target_emergency = int(expenses * 6)
        recommendations.append({
            "type": "emergency_cushion",
            "priority": "Critical" if months_covered < 1.5 else "High",
            "title": "Emergency Reserve Below Safe Threshold",
            "message": (
                f"Your current liquid reserve covers only {months_covered:.1f} months of living expenses. "
                f"Standard financial resilience requires a 3 to 6-month buffer ({fmt_inr(target_emergency, decimals=0)})."
            ),
            "impact": "Protects against sudden income shocks",
        })

    return recommendations


# --- 6. Cash Flow Forecasting & Shortfall Detection Engine ---
def forecast_cash_flow(
    historical_daily_flows: List[Tuple[str, int]],
    current_balance: int,
    days_ahead: int = 30,
    scheduled_flows: Optional[List[Dict[str, Any]]] = None,
    as_of_date: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """
    Cash-flow forecast over integer paise:
    - Zero-fills all missing calendar days in history up to as_of_date (or last historical date).
    - Fits linear regression trend + day-of-week additive weekly seasonality.
    - Incorporates dated unpaid receivables (+) and payables (-) on their due dates.
    - Computes 95% confidence band (upper_bound, lower_bound).
    """
    sched_by_date: Dict[str, int] = defaultdict(int)
    if scheduled_flows:
        for item in scheduled_flows:
            status = item.get("status", "pending")
            if status == "paid":
                continue
            due_str = (item.get("due_date") or item.get("date") or "")[:10]
            if not due_str:
                continue
            amt = int(item["amount"])
            inv_type = item.get("type")
            if inv_type == "receivable":
                sched_by_date[due_str] += abs(amt)
            elif inv_type == "payable":
                sched_by_date[due_str] -= abs(amt)
            else:
                sched_by_date[due_str] += amt

    if not historical_daily_flows:
        anchor_dt = datetime.strptime(as_of_date[:10], "%Y-%m-%d") if as_of_date else datetime.now()
        forecast = []
        acc_bal = int(current_balance)
        for i in range(1, days_ahead + 1):
            d_str = (anchor_dt + timedelta(days=i)).strftime("%Y-%m-%d")
            sched_net = sched_by_date.get(d_str, 0)
            acc_bal += sched_net
            forecast.append({
                "date": d_str,
                "projected_balance": acc_bal,
                "projected_daily_flow": sched_net,
                "scheduled_net": sched_net,
                "upper_bound": acc_bal,
                "lower_bound": acc_bal,
            })
        return forecast

    # Aggregate raw flows by YYYY-MM-DD and zero-fill missing days
    raw_map: Dict[str, int] = defaultdict(int)
    for d_str, flow in historical_daily_flows:
        raw_map[d_str[:10]] += int(flow)

    parsed_dates = [datetime.strptime(d, "%Y-%m-%d") for d in raw_map]
    start_dt = min(parsed_dates)
    max_hist_dt = max(parsed_dates)
    end_dt = (
        max(max_hist_dt, datetime.strptime(as_of_date[:10], "%Y-%m-%d"))
        if as_of_date
        else max_hist_dt
    )

    filled_series: List[Tuple[datetime, float]] = []
    cur_dt = start_dt
    while cur_dt <= end_dt:
        key = cur_dt.strftime("%Y-%m-%d")
        filled_series.append((cur_dt, float(raw_map.get(key, 0))))
        cur_dt += timedelta(days=1)

    n = len(filled_series)
    y_flows = [pt[1] for pt in filled_series]
    x_indices = list(range(n))

    x_mean = sum(x_indices) / n
    y_mean = sum(y_flows) / n
    numerator = sum((x_indices[i] - x_mean) * (y_flows[i] - y_mean) for i in range(n))
    denominator = sum((x_indices[i] - x_mean) ** 2 for i in range(n))

    slope = numerator / denominator if denominator != 0 else 0.0
    intercept = y_mean - (slope * x_mean)

    residuals = [y_flows[i] - (slope * x_indices[i] + intercept) for i in range(n)]

    # Weekly seasonality (day-of-week additive offsets, centered around 0)
    weekday_adj: Dict[int, float] = {}
    if n >= 7:
        wd_groups: Dict[int, List[float]] = defaultdict(list)
        for (dt, _), res in zip(filled_series, residuals):
            wd_groups[dt.weekday()].append(res)
        raw_wd = {wd: sum(vals) / len(vals) for wd, vals in wd_groups.items()}
        mean_wd = sum(raw_wd.values()) / len(raw_wd) if raw_wd else 0.0
        weekday_adj = {wd: val - mean_wd for wd, val in raw_wd.items()}

    adj_residuals = [
        residuals[i] - weekday_adj.get(filled_series[i][0].weekday(), 0.0)
        for i in range(n)
    ]
    res_var = sum(r ** 2 for r in adj_residuals) / max(1, n - 2) if n > 2 else 100_000_000.0
    std_err = math.sqrt(res_var)

    forecast = []
    accumulated_balance = float(current_balance)

    for day in range(1, days_ahead + 1):
        future_dt = end_dt + timedelta(days=day)
        future_str = future_dt.strftime("%Y-%m-%d")
        future_x = n - 1 + day

        trend_flow = (slope * future_x) + intercept
        seasonal_flow = weekday_adj.get(future_dt.weekday(), 0.0)
        sched_net = sched_by_date.get(future_str, 0)

        predicted_daily_net = trend_flow + seasonal_flow + sched_net
        accumulated_balance += predicted_daily_net
        uncertainty = 1.96 * std_err * math.sqrt(day)

        forecast.append({
            "date": future_str,
            "projected_balance": int(round(accumulated_balance)),
            "projected_daily_flow": int(round(predicted_daily_net)),
            "scheduled_net": int(sched_net),
            "upper_bound": int(round(accumulated_balance + uncertainty)),
            "lower_bound": int(round(accumulated_balance - uncertainty)),
        })

    return forecast


def detect_shortfall(
    forecast: List[Dict[str, Any]],
    unpaid_invoices: Optional[List[Dict[str, Any]]] = None,
) -> Optional[Dict[str, Any]]:
    """
    Detects the first forecast date where the 95% confidence lower bound dips below 0 paise,
    computes the shortfall amount, and identifies unpaid receivable invoices that resolve it.
    """
    first_bad = next((entry for entry in forecast if int(entry["lower_bound"]) < 0), None)
    if not first_bad:
        return None

    shortfall_date = first_bad["date"]
    shortfall_amount = abs(int(first_bad["lower_bound"]))

    receivables = [
        inv for inv in (unpaid_invoices or [])
        if inv.get("type") == "receivable" and inv.get("status") in ("pending", "overdue")
    ]

    # Prefer overdue receivables or receivables due after the shortfall date (not already counted by shortfall_date)
    eligible = [
        inv for inv in receivables
        if inv.get("status") == "overdue" or inv.get("due_date", "") > shortfall_date
    ]
    if not eligible:
        eligible = receivables

    # If a single invoice covers the shortfall, pick the overdue one or smallest >= shortfall_amount
    single_covers = [inv for inv in eligible if int(inv["amount"]) >= shortfall_amount]
    if single_covers:
        single_covers.sort(key=lambda i: (0 if i.get("status") == "overdue" else 1, int(i["amount"])))
        recommended = [single_covers[0]]
    else:
        # Greedy largest-first (overdue first) to cover shortfall
        ordered = sorted(
            eligible,
            key=lambda i: (0 if i.get("status") == "overdue" else 1, -int(i["amount"])),
        )
        recommended = []
        running = 0
        for inv in ordered:
            recommended.append(inv)
            running += int(inv["amount"])
            if running >= shortfall_amount:
                break

    covered_total = sum(int(i["amount"]) for i in recommended)
    overdue_list = [inv for inv in receivables if inv.get("status") == "overdue"]
    return {
        "has_shortfall": True,
        "date": shortfall_date,
        "shortfall_amount": shortfall_amount,
        "projected_balance": int(first_bad["projected_balance"]),
        "lower_bound": int(first_bad["lower_bound"]),
        "recommended_invoices": recommended,
        "overdue_invoices": overdue_list,
        "covered": covered_total >= shortfall_amount,
    }
