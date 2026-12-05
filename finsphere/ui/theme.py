"""
FinSphere UI Theme & Design Tokens
All CSS lives exclusively in this file. No inline styles elsewhere.
"""

import streamlit as st

TOKENS = {
    "bg": "#0B0D12",
    "surface": "#12151C",
    "raised": "#181C25",
    "border": "rgba(255, 255, 255, 0.06)",
    "border_strong": "rgba(255, 255, 255, 0.12)",
    "highlight": "rgba(255, 255, 255, 0.04)",
    "text_primary": "#EDEFF4",
    "text_secondary": "#9AA3B5",
    "text_tertiary": "#5E687C",
    "accent": "#6C8CFF",
    "positive": "#3DD9A4",
    "negative": "#FF6B7A",
    "warning": "#FFB454",
    "radius_card": "14px",
    "radius_control": "10px",
    "radius_pill": "999px",
}

THEME_CSS = """
<style>
@import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&display=swap');

:root {
    --fs-bg: #0B0D12;
    --fs-surface: #12151C;
    --fs-raised: #181C25;
    --fs-border: rgba(255, 255, 255, 0.06);
    --fs-border-strong: rgba(255, 255, 255, 0.12);
    --fs-highlight: rgba(255, 255, 255, 0.04);
    --fs-text-primary: #EDEFF4;
    --fs-text-secondary: #9AA3B5;
    --fs-text-tertiary: #5E687C;
    --fs-accent: #6C8CFF;
    --fs-positive: #3DD9A4;
    --fs-negative: #FF6B7A;
    --fs-warning: #FFB454;
    --fs-radius-card: 14px;
    --fs-radius-control: 10px;
    --fs-radius-pill: 999px;
}

/* Base app shell & typography */
html, body, [data-testid="stAppViewContainer"], .stApp {
    background-color: var(--fs-bg) !important;
    color: var(--fs-text-primary) !important;
    font-family: 'Inter', -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif !important;
    overflow-x: hidden !important;
    max-width: 100vw !important;
}

[data-testid="stMain"], [data-testid="stMainBlockContainer"], .block-container {
    max-width: 100% !important;
    box-sizing: border-box !important;
}

/* Container-scoped scrolling for tables, code blocks, and charts */
[data-testid="stDataFrame"],
[data-testid="stTable"],
[data-testid="stCode"],
pre {
    max-width: 100% !important;
    overflow-x: auto !important;
    box-sizing: border-box !important;
}

.fs-num, .fs-hero-val, .fs-stat-val, .fs-pill, .fs-alert-amt, .fs-row-amt, [data-testid="stDataFrame"] {
    font-variant-numeric: tabular-nums !important;
}

/* Hide Streamlit default menu/deploy/footer while preserving mobile sidebar expand button */
#MainMenu, footer, [data-testid="stDecoration"], [data-testid="stStatusWidget"], [data-testid="stAppDeployButton"], [data-testid="stMainMenu"] {
    display: none !important;
    visibility: hidden !important;
}

header[data-testid="stHeader"] {
    background: transparent !important;
    border: none !important;
    height: 3.25rem !important;
}

[data-testid="stExpandSidebarButton"],
[data-testid="stExpandSidebarButton"] button,
[data-testid="stSidebarCollapseButton"],
[data-testid="stSidebarCollapseButton"] button {
    color: var(--fs-text-primary) !important;
    visibility: visible !important;
    display: inline-flex !important;
    align-items: center !important;
    justify-content: center !important;
    min-width: 44px !important;
    min-height: 44px !important;
    width: 44px !important;
    height: 44px !important;
}

/* Style Streamlit native bordered containers as FinSphere surface cards */
[data-testid="stVerticalBlockBorderWrapper"] {
    background-color: var(--fs-surface) !important;
    border: 1px solid var(--fs-border) !important;
    box-shadow: inset 0 1px 0 var(--fs-highlight), 0 8px 24px rgba(0, 0, 0, 0.22) !important;
    border-radius: var(--fs-radius-card) !important;
    padding: 16px 20px !important;
    margin-bottom: 16px !important;
}

.block-container {
    padding-top: 1.5rem !important;
    padding-bottom: 3rem !important;
    padding-left: 2rem !important;
    padding-right: 2rem !important;
    max-width: 1380px !important;
}

/* Sidebar styling */
[data-testid="stSidebar"] {
    background-color: var(--fs-surface) !important;
    border-right: 1px solid var(--fs-border) !important;
}

[data-testid="stSidebar"] > div:first-child {
    padding-top: 1.25rem;
}

.fs-brand {
    padding: 4px 4px 16px 4px;
    border-bottom: 1px solid var(--fs-border);
    margin-bottom: 16px;
}
.fs-brand-name {
    font-size: 20px;
    font-weight: 600;
    color: var(--fs-text-primary);
    letter-spacing: -0.02em;
    line-height: 1.2;
}
.fs-brand-tag {
    font-size: 12px;
    color: var(--fs-text-tertiary);
    letter-spacing: 0.06em;
    text-transform: uppercase;
    margin-top: 4px;
}

/* Sidebar status & profile cards */
.fs-sidebar-card {
    background-color: var(--fs-raised);
    border: 1px solid var(--fs-border);
    box-shadow: inset 0 1px 0 var(--fs-highlight);
    border-radius: var(--fs-radius-card);
    padding: 12px 14px;
    margin: 12px 0;
}
.fs-sidebar-row {
    display: flex;
    justify-content: space-between;
    align-items: center;
    font-size: 13px;
    color: var(--fs-text-secondary);
    padding: 4px 0;
}
.fs-sidebar-count {
    font-weight: 600;
    font-variant-numeric: tabular-nums;
}
.fs-sidebar-count-pos { color: var(--fs-positive); }
.fs-sidebar-count-warn { color: var(--fs-warning); }
.fs-sidebar-count-neg { color: var(--fs-negative); }

/* Controls & buttons (>= 44px accessible tap targets) */
.stButton > button,
.stFormSubmitButton > button,
.stDownloadButton > button,
[data-testid="stLinkButton"] > a {
    background-color: var(--fs-raised) !important;
    color: var(--fs-text-primary) !important;
    border: 1px solid var(--fs-border-strong) !important;
    border-radius: var(--fs-radius-control) !important;
    font-size: 13px !important;
    font-weight: 500 !important;
    min-height: 44px !important;
    padding: 0.55rem 0.9rem !important;
    transition: background-color 150ms ease, border-color 150ms ease, transform 150ms ease !important;
}
.stButton > button:hover,
.stFormSubmitButton > button:hover,
.stDownloadButton > button:hover,
[data-testid="stLinkButton"] > a:hover {
    background-color: #202531 !important;
    border-color: rgba(108, 140, 255, 0.45) !important;
}
.stButton > button[kind="primary"],
.stFormSubmitButton > button[kind="primary"],
[data-testid="stLinkButton"] > a[kind="primary"] {
    background-color: var(--fs-accent) !important;
    color: #0B0D12 !important;
    border-color: var(--fs-accent) !important;
    font-weight: 600 !important;
}
.stButton > button[kind="primary"]:hover,
.stFormSubmitButton > button[kind="primary"]:hover,
[data-testid="stLinkButton"] > a[kind="primary"]:hover {
    background-color: #829EFF !important;
    border-color: #829EFF !important;
}

div[data-baseweb="input"] > div,
div[data-baseweb="select"] > div,
div[data-baseweb="textarea"] > div {
    background-color: var(--fs-raised) !important;
    border-color: var(--fs-border-strong) !important;
    border-radius: var(--fs-radius-control) !important;
    color: var(--fs-text-primary) !important;
    min-height: 44px !important;
}

[data-testid="stSidebar"] [role="radiogroup"] label,
[data-testid="stCheckbox"] label,
[data-testid="stRadio"] label {
    min-height: 44px !important;
    display: flex !important;
    align-items: center !important;
}

[data-testid="stTabs"] [role="tablist"] {
    gap: 8px;
    border-bottom: 1px solid var(--fs-border);
    padding-bottom: 4px;
    overflow-x: auto !important;
    flex-wrap: nowrap !important;
    max-width: 100% !important;
    -webkit-overflow-scrolling: touch;
}
[data-testid="stTabs"] [role="tab"],
[data-testid="stTabs"] [data-testid="stTab"],
[data-testid="stTabs"] [role="tab"][aria-selected="true"] {
    border-radius: var(--fs-radius-control) !important;
    color: var(--fs-text-secondary) !important;
    font-size: 13px !important;
    font-weight: 500 !important;
    height: 44px !important;
    min-height: 44px !important;
    padding: 8px 14px !important;
    flex: 0 0 auto !important;
    white-space: nowrap !important;
    display: inline-flex !important;
    align-items: center !important;
    transition: color 150ms ease, background-color 150ms ease !important;
}
[data-testid="stExpander"] summary,
[data-testid="stFileUploaderDropzone"] button,
[data-testid="stNumberInput"] button {
    min-height: 44px !important;
    min-width: 44px !important;
}
[data-testid="stTabs"] [role="tab"][aria-selected="true"] {
    background-color: var(--fs-raised) !important;
    color: var(--fs-text-primary) !important;
}

/* Section Headers */
.fs-page-header {
    display: flex;
    justify-content: space-between;
    align-items: flex-end;
    gap: 16px;
    margin-bottom: 24px;
    flex-wrap: wrap;
}
.fs-page-title {
    font-size: 28px;
    font-weight: 600;
    letter-spacing: -0.02em;
    color: var(--fs-text-primary);
    line-height: 1.2;
}
.fs-page-sub {
    font-size: 13px;
    color: var(--fs-text-secondary);
    margin-top: 4px;
}
.fs-sec-header {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 12px;
    flex-wrap: wrap;
    margin: 20px 0 12px 0;
}
.fs-sec-title {
    font-size: 15px;
    font-weight: 600;
    color: var(--fs-text-primary);
}
.fs-sec-sub {
    font-size: 12px;
    color: var(--fs-text-secondary);
}

/* Surfaces & Cards */
.fs-card {
    background-color: var(--fs-surface);
    border: 1px solid var(--fs-border);
    box-shadow: inset 0 1px 0 var(--fs-highlight), 0 8px 24px rgba(0, 0, 0, 0.22);
    border-radius: var(--fs-radius-card);
    padding: 20px;
    margin-bottom: 16px;
    transition: border-color 150ms ease, background-color 150ms ease;
}
.fs-card:hover {
    border-color: var(--fs-border-strong);
}

.fs-stat-card {
    background-color: var(--fs-surface);
    border: 1px solid var(--fs-border);
    box-shadow: inset 0 1px 0 var(--fs-highlight), 0 6px 18px rgba(0, 0, 0, 0.2);
    border-radius: var(--fs-radius-card);
    padding: 18px 20px;
    margin-bottom: 16px;
    transition: border-color 150ms ease, transform 150ms ease;
}
.fs-stat-card:hover {
    border-color: var(--fs-border-strong);
    transform: translateY(-1px);
}
.fs-label {
    font-size: 12px;
    font-weight: 500;
    text-transform: uppercase;
    letter-spacing: 0.06em;
    color: var(--fs-text-secondary);
    margin-bottom: 8px;
}
.fs-stat-val {
    font-size: clamp(20px, 2.1vw, 28px);
    font-weight: 600;
    letter-spacing: -0.02em;
    color: var(--fs-text-primary);
    line-height: 1.15;
    white-space: nowrap;
}
.fs-nowrap {
    white-space: nowrap;
}
.fs-stat-sub {
    font-size: 12px;
    color: var(--fs-text-secondary);
    margin-top: 8px;
}

/* Hero Number */
.fs-hero-card {
    background-color: var(--fs-surface);
    border: 1px solid var(--fs-border);
    box-shadow: inset 0 1px 0 var(--fs-highlight), 0 10px 30px rgba(0, 0, 0, 0.28);
    border-radius: var(--fs-radius-card);
    padding: 24px;
    margin-bottom: 20px;
}
.fs-hero-val {
    font-size: 44px;
    font-weight: 600;
    letter-spacing: -0.02em;
    color: var(--fs-text-primary);
    line-height: 1.08;
    margin: 6px 0 12px 0;
}
.fs-hero-meta {
    display: flex;
    align-items: center;
    gap: 10px;
    flex-wrap: wrap;
}

/* Pills & Badges */
.fs-pill {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    padding: 4px 10px;
    border-radius: var(--fs-radius-pill);
    font-size: 12px;
    font-weight: 500;
    line-height: 1.2;
    border: 1px solid var(--fs-border);
    background-color: var(--fs-raised);
    color: var(--fs-text-secondary);
}
.fs-pill-positive {
    background-color: rgba(61, 217, 164, 0.10);
    border-color: rgba(61, 217, 164, 0.25);
    color: var(--fs-positive);
}
.fs-pill-negative {
    background-color: rgba(255, 107, 122, 0.10);
    border-color: rgba(255, 107, 122, 0.25);
    color: var(--fs-negative);
}
.fs-pill-warning {
    background-color: rgba(255, 180, 84, 0.12);
    border-color: rgba(255, 180, 84, 0.28);
    color: var(--fs-warning);
}
.fs-pill-accent {
    background-color: rgba(108, 140, 255, 0.12);
    border-color: rgba(108, 140, 255, 0.28);
    color: var(--fs-accent);
}
.fs-pill-neutral {
    background-color: var(--fs-raised);
    border-color: var(--fs-border-strong);
    color: var(--fs-text-secondary);
}

/* Severity Dots & Attention Rows */
.fs-dot {
    width: 8px;
    height: 8px;
    border-radius: 50%;
    display: inline-block;
    flex-shrink: 0;
}
.fs-dot-critical, .fs-dot-negative { background-color: var(--fs-negative); }
.fs-dot-high, .fs-dot-medium, .fs-dot-warning { background-color: var(--fs-warning); }
.fs-dot-low, .fs-dot-positive { background-color: var(--fs-positive); }
.fs-dot-accent { background-color: var(--fs-accent); }

.fs-alert-row {
    background-color: var(--fs-raised);
    border: 1px solid var(--fs-border);
    border-radius: 10px;
    padding: 12px 14px;
    margin-bottom: 10px;
    transition: border-color 150ms ease;
}
.fs-alert-row:hover {
    border-color: var(--fs-border-strong);
}
.fs-alert-top {
    display: flex;
    align-items: center;
    gap: 8px;
    margin-bottom: 4px;
}
.fs-alert-title {
    font-size: 13px;
    font-weight: 600;
    color: var(--fs-text-primary);
}
.fs-alert-msg {
    font-size: 12px;
    color: var(--fs-text-secondary);
    line-height: 1.45;
}

/* Progress Bars (Thin 6px tracks) */
.fs-prog-wrap {
    margin-bottom: 14px;
}
.fs-prog-head {
    display: flex;
    justify-content: space-between;
    align-items: baseline;
    gap: 8px;
    margin-bottom: 6px;
}
.fs-prog-name {
    font-size: 13px;
    font-weight: 500;
    color: var(--fs-text-primary);
}
.fs-prog-vals {
    font-size: 12px;
    color: var(--fs-text-secondary);
    font-variant-numeric: tabular-nums;
}
.fs-prog-track {
    width: 100%;
    height: 6px;
    background-color: var(--fs-raised);
    border-radius: var(--fs-radius-pill);
    overflow: hidden;
    border: 1px solid var(--fs-border);
}
.fs-prog-fill {
    height: 100%;
    border-radius: var(--fs-radius-pill);
    transition: width 250ms ease;
}
.fs-prog-accent { background-color: var(--fs-accent); fill: var(--fs-accent); }
.fs-prog-positive { background-color: var(--fs-positive); fill: var(--fs-positive); }
.fs-prog-warning { background-color: var(--fs-warning); fill: var(--fs-warning); }
.fs-prog-negative { background-color: var(--fs-negative); fill: var(--fs-negative); }

/* SVG Progress Ring */
.fs-goal-card {
    background-color: var(--fs-surface);
    border: 1px solid var(--fs-border);
    box-shadow: inset 0 1px 0 var(--fs-highlight);
    border-radius: var(--fs-radius-card);
    padding: 16px 18px;
    margin-bottom: 12px;
    display: flex;
    align-items: center;
    gap: 16px;
}
.fs-goal-info {
    flex: 1;
    min-width: 0;
}
.fs-goal-title {
    font-size: 15px;
    font-weight: 600;
    color: var(--fs-text-primary);
}
.fs-goal-sub {
    font-size: 12px;
    color: var(--fs-text-secondary);
    margin-top: 4px;
}
.fs-ring-bg {
    fill: none;
    stroke: var(--fs-raised);
    stroke-width: 6;
}
.fs-ring-fg {
    fill: none;
    stroke: var(--fs-accent);
    stroke-width: 6;
    stroke-linecap: round;
    transform: rotate(-90deg);
    transform-origin: 50% 50%;
}
.fs-ring-text {
    fill: var(--fs-text-primary);
    font-size: 12px;
    font-weight: 600;
    text-anchor: middle;
    dominant-baseline: central;
    font-variant-numeric: tabular-nums;
}

/* Shortfall & Status Banners */
.fs-banner-warning {
    background-color: rgba(255, 180, 84, 0.08);
    border: 1px solid rgba(255, 180, 84, 0.28);
    border-radius: var(--fs-radius-card);
    padding: 16px 20px;
    margin-bottom: 16px;
}
.fs-banner-title {
    font-size: 15px;
    font-weight: 600;
    color: var(--fs-warning);
    margin-bottom: 4px;
}
.fs-banner-desc {
    font-size: 13px;
    color: var(--fs-text-primary);
}

/* Approval & Timeline Cards */
.fs-appr-card {
    background-color: var(--fs-surface);
    border: 1px solid var(--fs-border);
    box-shadow: inset 0 1px 0 var(--fs-highlight);
    border-radius: var(--fs-radius-card);
    padding: 18px 20px;
    margin-bottom: 12px;
}
.fs-appr-head {
    display: flex;
    justify-content: space-between;
    align-items: flex-start;
    gap: 12px;
    flex-wrap: wrap;
}
.fs-appr-merchant {
    font-size: 15px;
    font-weight: 600;
    color: var(--fs-text-primary);
}
.fs-appr-amt {
    font-size: 20px;
    font-weight: 600;
    color: var(--fs-text-primary);
    font-variant-numeric: tabular-nums;
}
.fs-appr-meta {
    font-size: 12px;
    color: var(--fs-text-secondary);
    margin-top: 6px;
}

/* Payment State Machine Timeline */
.fs-timeline {
    display: flex;
    align-items: center;
    gap: 8px;
    flex-wrap: wrap;
    margin-top: 10px;
}
.fs-step {
    font-size: 12px;
    padding: 4px 10px;
    border-radius: var(--fs-radius-pill);
    border: 1px solid var(--fs-border);
    color: var(--fs-text-tertiary);
    background-color: var(--fs-bg);
}
.fs-step-done {
    color: var(--fs-positive);
    border-color: rgba(61, 217, 164, 0.3);
    background-color: rgba(61, 217, 164, 0.08);
}
.fs-step-failed {
    color: var(--fs-negative);
    border-color: rgba(255, 107, 122, 0.3);
    background-color: rgba(255, 107, 122, 0.08);
}
.fs-step-active {
    color: var(--fs-accent);
    border-color: rgba(108, 140, 255, 0.35);
    background-color: rgba(108, 140, 255, 0.10);
}
.fs-step-arrow {
    font-size: 12px;
    color: var(--fs-text-tertiary);
}

/* Empty State & Skeleton Loader */
.fs-empty {
    background-color: var(--fs-surface);
    border: 1px dashed var(--fs-border-strong);
    border-radius: var(--fs-radius-card);
    padding: 28px 20px;
    text-align: center;
    margin-bottom: 16px;
}
.fs-empty-title {
    font-size: 15px;
    font-weight: 600;
    color: var(--fs-text-primary);
}
.fs-empty-sub {
    font-size: 13px;
    color: var(--fs-text-secondary);
    margin-top: 4px;
}

@keyframes fs-shimmer {
    0% { background-position: -200% 0; }
    100% { background-position: 200% 0; }
}
.fs-skeleton {
    border-radius: var(--fs-radius-control);
    background: linear-gradient(90deg, var(--fs-surface) 25%, var(--fs-raised) 50%, var(--fs-surface) 75%);
    background-size: 200% 100%;
    animation: fs-shimmer 1.4s infinite;
    height: 18px;
    margin-bottom: 10px;
}
.fs-skeleton-lg {
    height: 76px;
    border-radius: var(--fs-radius-card);
}

/* Ledger Row Cards */
.fs-tx-row {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 12px;
    padding: 12px 14px;
    background-color: var(--fs-surface);
    border: 1px solid var(--fs-border);
    border-radius: 10px;
    margin-bottom: 8px;
    transition: border-color 150ms ease;
}
.fs-tx-row:hover {
    border-color: var(--fs-border-strong);
}
.fs-tx-main {
    min-width: 0;
    flex: 1;
}
.fs-tx-desc {
    font-size: 13px;
    font-weight: 500;
    color: var(--fs-text-primary);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
}
.fs-tx-meta {
    font-size: 12px;
    color: var(--fs-text-secondary);
    margin-top: 4px;
    display: flex;
    align-items: center;
    gap: 8px;
    flex-wrap: wrap;
}
.fs-row-amt {
    font-size: 15px;
    font-weight: 600;
    white-space: nowrap;
}
.fs-amt-pos { color: var(--fs-positive); }
.fs-amt-neg { color: var(--fs-negative); }

/* Mobile Responsiveness (390px and narrow screens) */
@media (max-width: 640px) {
    html, body, [data-testid="stAppViewContainer"], .stApp, [data-testid="stMain"] {
        overflow-x: hidden !important;
        max-width: 100vw !important;
    }
    .block-container {
        padding-left: 0.75rem !important;
        padding-right: 0.75rem !important;
        padding-top: 3.75rem !important;
        max-width: 100% !important;
    }
    header[data-testid="stHeader"] {
        background-color: rgba(11, 13, 18, 0.92) !important;
        backdrop-filter: blur(8px);
        border-bottom: 1px solid var(--fs-border) !important;
    }
    /* Force Streamlit columns to stack cleanly at 390px */
    [data-testid="stHorizontalBlock"] {
        flex-direction: column !important;
        gap: 10px !important;
    }
    [data-testid="stHorizontalBlock"] > [data-testid="stColumn"] {
        width: 100% !important;
        flex: 1 1 100% !important;
        min-width: 0 !important;
    }
    .fs-hero-val {
        font-size: 30px;
    }
    .fs-stat-val {
        font-size: 22px;
    }
    .fs-page-title {
        font-size: 22px;
    }
    .fs-sec-header {
        flex-direction: column;
        align-items: flex-start;
        gap: 4px;
    }
    .fs-card, .fs-hero-card, .fs-stat-card, .fs-appr-card, .fs-banner-warning, [data-testid="stVerticalBlockBorderWrapper"] {
        padding: 14px 14px !important;
        max-width: 100% !important;
        box-sizing: border-box !important;
    }
    [data-testid="stTabs"] [role="tablist"] {
        gap: 4px;
    }
    [data-testid="stTabs"] [role="tab"] {
        font-size: 12px !important;
        padding: 8px 10px !important;
        height: 44px !important;
        min-height: 44px !important;
    }
    .fs-tx-row {
        flex-direction: column;
        align-items: flex-start;
        max-width: 100% !important;
        box-sizing: border-box !important;
    }
    .fs-tx-desc, .fs-appr-merchant, .fs-alert-msg, .fs-banner-desc, .fs-goal-title {
        white-space: normal !important;
        overflow-wrap: anywhere !important;
        word-break: break-word !important;
    }
    .fs-goal-card {
        flex-wrap: wrap;
        gap: 12px;
    }
    .js-plotly-plot, .plot-container, [data-testid="stPlotlyChart"] {
        max-width: 100% !important;
        overflow-x: hidden !important;
    }
}
</style>
"""


def inject_theme() -> None:
    """Inject global FinSphere dark fintech CSS once per render."""
    st.markdown(THEME_CSS, unsafe_allow_html=True)
