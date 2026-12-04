"""
FinSphere UI - Reusable Minimalist Fintech Components
All visual styling uses CSS classes defined in finsphere/ui/theme.py (no inline styles).
"""

import html
import math
from typing import Optional
import streamlit as st

from finsphere.money import fmt_inr


def _esc(val: object) -> str:
    return html.escape(str(val or ""))


def page_header(title: str, subtitle: str = "") -> None:
    sub_html = f'<div class="fs-page-sub">{_esc(subtitle)}</div>' if subtitle else ""
    st.markdown(
        f'<div class="fs-page-header"><div><div class="fs-page-title">{_esc(title)}</div>{sub_html}</div></div>',
        unsafe_allow_html=True,
    )


def section_header(title: str, subtitle: str = "") -> None:
    sub_html = f'<div class="fs-sec-sub">{_esc(subtitle)}</div>' if subtitle else ""
    st.markdown(
        f'<div class="fs-sec-header"><div class="fs-sec-title">{_esc(title)}</div>{sub_html}</div>',
        unsafe_allow_html=True,
    )


def delta_pill(text: str, tone: str = "neutral") -> str:
    tone_cls = tone if tone in ("positive", "negative", "warning", "accent", "neutral") else "neutral"
    return f'<span class="fs-pill fs-pill-{tone_cls}">{_esc(text)}</span>'


def status_pill(label: str, tone: Optional[str] = None) -> str:
    if tone is None:
        low = label.lower()
        if low in ("completed", "paid", "approved", "verified", "healthy", "active", "optimal"):
            tone = "positive"
        elif low in ("failed", "overdue", "rejected", "critical", "reversed"):
            tone = "negative"
        elif low in ("pending", "pending_approval", "flagged", "warning", "low stock", "expired", "high", "medium"):
            tone = "warning"
        elif low in ("initiated",):
            tone = "accent"
        else:
            tone = "neutral"
    return f'<span class="fs-pill fs-pill-{tone}">{_esc(label)}</span>'


def hero_number(
    label: str,
    amount_paise: int,
    delta_text: str = "",
    delta_tone: str = "positive",
    context_text: str = "",
) -> None:
    pill_html = delta_pill(delta_text, delta_tone) if delta_text else ""
    ctx_html = f'<span class="fs-sec-sub">{_esc(context_text)}</span>' if context_text else ""
    st.markdown(
        f"""
        <div class="fs-hero-card">
            <div class="fs-label">{_esc(label)}</div>
            <div class="fs-hero-val">{_esc(fmt_inr(amount_paise))}</div>
            <div class="fs-hero-meta">{pill_html}{ctx_html}</div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def stat_card(
    label: str,
    value: str,
    subtitle: str = "",
    tone: str = "neutral",
) -> None:
    sub_html = f'<div class="fs-stat-sub">{delta_pill(subtitle, tone) if tone != "neutral" else _esc(subtitle)}</div>' if subtitle else ""
    st.markdown(
        f"""
        <div class="fs-stat-card">
            <div class="fs-label">{_esc(label)}</div>
            <div class="fs-stat-val fs-num">{_esc(value)}</div>
            {sub_html}
        </div>
        """,
        unsafe_allow_html=True,
    )


def alert_row(title: str, message: str, severity: str = "medium") -> None:
    sev = severity.lower() if severity else "medium"
    dot_cls = {
        "critical": "critical",
        "high": "warning",
        "medium": "warning",
        "low": "positive",
    }.get(sev, "accent")
    st.markdown(
        f"""
        <div class="fs-alert-row">
            <div class="fs-alert-top">
                <span class="fs-dot fs-dot-{dot_cls}"></span>
                <span class="fs-alert-title">{_esc(title)}</span>
            </div>
            <div class="fs-alert-msg">{_esc(message)}</div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def progress_bar(
    label: str,
    spent_paise: int,
    allocated_paise: int,
    unit_suffix: str = "",
) -> None:
    ratio = (spent_paise / allocated_paise) if allocated_paise > 0 else 0.0
    pct_display = round(ratio * 100, 1)
    fill_pct = min(100, max(0, int(round(ratio * 100))))

    if ratio >= 1.0:
        fill_cls = "negative"
    elif ratio >= 0.80:
        fill_cls = "warning"
    else:
        fill_cls = "accent"

    right_text = f"{fmt_inr(spent_paise, decimals=0)} / {fmt_inr(allocated_paise, decimals=0)} ({pct_display:.0f}%)"
    if unit_suffix:
        right_text = f"{right_text} · {unit_suffix}"

    # Pure SVG bar avoids inline style="width:..." attributes completely
    st.markdown(
        f"""
        <div class="fs-prog-wrap">
            <div class="fs-prog-head">
                <span class="fs-prog-name">{_esc(label)}</span>
                <span class="fs-prog-vals">{_esc(right_text)}</span>
            </div>
            <div class="fs-prog-track">
                <svg width="100%" height="6" viewBox="0 0 100 6" preserveAspectRatio="none">
                    <rect x="0" y="0" width="{fill_pct}" height="6" rx="3" class="fs-prog-fill fs-prog-{fill_cls}" fill="currentColor"></rect>
                </svg>
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def goal_ring_card(
    title: str,
    category: str,
    current_paise: int,
    target_paise: int,
    eta_text: str,
) -> None:
    pct = min(1.0, max(0.0, current_paise / target_paise)) if target_paise > 0 else 0.0
    radius = 24
    circumference = 2 * math.pi * radius
    offset = circumference * (1.0 - pct)
    pct_label = f"{int(round(pct * 100))}%"

    st.markdown(
        f"""
        <div class="fs-goal-card">
            <svg width="64" height="64" viewBox="0 0 64 64">
                <circle cx="32" cy="32" r="{radius}" class="fs-ring-bg"></circle>
                <circle cx="32" cy="32" r="{radius}" class="fs-ring-fg"
                    stroke-dasharray="{circumference:.2f}"
                    stroke-dashoffset="{offset:.2f}"></circle>
                <text x="32" y="32" class="fs-ring-text">{pct_label}</text>
            </svg>
            <div class="fs-goal-info">
                <div class="fs-goal-title">{_esc(title)}</div>
                <div class="fs-goal-sub fs-num">
                    {_esc(fmt_inr(current_paise, decimals=0))} of {_esc(fmt_inr(target_paise, decimals=0))} · {_esc(category)} · ETA: {_esc(eta_text)}
                </div>
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def empty_state(title: str, subtitle: str = "") -> None:
    sub_html = f'<div class="fs-empty-sub">{_esc(subtitle)}</div>' if subtitle else ""
    st.markdown(
        f'<div class="fs-empty"><div class="fs-empty-title">{_esc(title)}</div>{sub_html}</div>',
        unsafe_allow_html=True,
    )


def skeleton(rows: int = 3) -> None:
    blocks = "".join('<div class="fs-skeleton"></div>' for _ in range(rows))
    st.markdown(f'<div class="fs-card">{blocks}</div>', unsafe_allow_html=True)
