"""
FinSphere UI - Shared Plotly Visualizations
All charts share the dark obsidian canvas (#0B0D12 / transparent),
faint horizontal gridlines only, tertiary axis labels (#5E687C),
and integer paise converted via money.from_paise() at the chart edge.
"""

from typing import Any, Dict, List, Optional, Tuple
import plotly.graph_objects as go

from finsphere.money import fmt_inr, from_paise
from finsphere.ui.theme import TOKENS

_BASE_LAYOUT = dict(
    plot_bgcolor="rgba(0,0,0,0)",
    paper_bgcolor="rgba(0,0,0,0)",
    font=dict(family="Inter, sans-serif", color=TOKENS["text_secondary"], size=12),
    hoverlabel=dict(
        bgcolor=TOKENS["raised"],
        bordercolor=TOKENS["border_strong"],
        font=dict(color=TOKENS["text_primary"], size=12),
    ),
)


def _apply_axes(fig: go.Figure, show_y_title: bool = False) -> go.Figure:
    fig.update_xaxes(
        showgrid=False,
        zeroline=False,
        tickfont=dict(color=TOKENS["text_tertiary"], size=11),
        linecolor=TOKENS["border"],
    )
    fig.update_yaxes(
        showgrid=True,
        gridcolor="rgba(255,255,255,0.05)",
        zeroline=False,
        tickfont=dict(color=TOKENS["text_tertiary"], size=11),
        title_text="INR (₹)" if show_y_title else None,
        title_font=dict(color=TOKENS["text_tertiary"], size=11),
    )
    return fig


def plot_hero_sparkline(daily_flows: List[Tuple[str, int]], current_balance: int) -> go.Figure:
    """Compact sparkline for hero net worth card."""
    fig = go.Figure()
    if daily_flows:
        dates = [d[0] for d in daily_flows]
        running = current_balance - sum(int(d[1]) for d in daily_flows)
        vals = []
        for _, flow in daily_flows:
            running += int(flow)
            vals.append(from_paise(running))
        fig.add_trace(
            go.Scatter(
                x=dates,
                y=vals,
                mode="lines",
                line=dict(color=TOKENS["accent"], width=2),
                fill="tozeroy",
                fillcolor="rgba(108, 140, 255, 0.12)",
                hovertemplate="%{x}: ₹%{y:,.0f}<extra></extra>",
            )
        )
    fig.update_layout(
        **_BASE_LAYOUT,
        height=72,
        margin=dict(l=0, r=0, t=4, b=0),
        showlegend=False,
        xaxis=dict(visible=False),
        yaxis=dict(visible=False),
    )
    return fig


def plot_cash_flow_area(daily_flows: List[Tuple[str, int]]) -> go.Figure:
    """Single-hue gradient area chart of cumulative / net cash flow."""
    fig = go.Figure()
    if not daily_flows:
        fig.add_annotation(
            text="No cash-flow history yet",
            showarrow=False,
            font=dict(color=TOKENS["text_tertiary"]),
        )
        fig.update_layout(**_BASE_LAYOUT, height=300, margin=dict(l=12, r=12, t=20, b=12))
        return _apply_axes(fig)

    dates = [x[0] for x in daily_flows]
    inflows = [from_paise(max(0, int(x[1]))) for x in daily_flows]
    outflows = [from_paise(abs(min(0, int(x[1])))) for x in daily_flows]
    net_flows = [from_paise(int(x[1])) for x in daily_flows]

    fig.add_trace(
        go.Scatter(
            x=dates,
            y=net_flows,
            name="Net Flow",
            mode="lines",
            line=dict(color=TOKENS["accent"], width=2.2),
            fill="tozeroy",
            fillcolor="rgba(108, 140, 255, 0.14)",
            hovertemplate="%{x}<br>Net: ₹%{y:,.0f}<extra></extra>",
        )
    )
    fig.add_trace(
        go.Bar(
            x=dates,
            y=inflows,
            name="Inflow",
            marker_color=TOKENS["positive"],
            opacity=0.65,
            hovertemplate="%{x}<br>Inflow: ₹%{y:,.0f}<extra></extra>",
        )
    )
    fig.add_trace(
        go.Bar(
            x=dates,
            y=outflows,
            name="Outflow",
            marker_color=TOKENS["negative"],
            opacity=0.65,
            hovertemplate="%{x}<br>Outflow: ₹%{y:,.0f}<extra></extra>",
        )
    )

    fig.update_layout(
        **_BASE_LAYOUT,
        barmode="group",
        height=310,
        margin=dict(l=12, r=12, t=34, b=12),
        legend=dict(
            orientation="h",
            yanchor="bottom",
            y=1.02,
            xanchor="right",
            x=1,
            font=dict(size=11, color=TOKENS["text_secondary"]),
        ),
    )
    return _apply_axes(fig, show_y_title=False)


def plot_category_donut(category_data: Dict[str, int]) -> go.Figure:
    """Minimalist donut with total spend centered inside the ring."""
    fig = go.Figure()
    if not category_data:
        fig.add_annotation(
            text="No expense breakdown available",
            showarrow=False,
            font=dict(color=TOKENS["text_tertiary"]),
        )
        fig.update_layout(**_BASE_LAYOUT, height=300, margin=dict(l=8, r=8, t=12, b=8))
        return fig

    sorted_items = sorted(category_data.items(), key=lambda kv: kv[1], reverse=True)
    labels = [k for k, _ in sorted_items]
    values = [from_paise(v) for _, v in sorted_items]
    total_paise = sum(int(v) for _, v in sorted_items)

    palette = [
        "#6C8CFF",
        "#5775E6",
        "#455FC4",
        "#3DD9A4",
        "#FFB454",
        "#FF6B7A",
        "#7D8BA5",
        "#5E687C",
    ]

    fig.add_trace(
        go.Pie(
            labels=labels,
            values=values,
            hole=0.68,
            marker=dict(colors=palette, line=dict(color=TOKENS["surface"], width=2)),
            textinfo="percent",
            textposition="inside",
            insidetextorientation="horizontal",
            textfont=dict(color=TOKENS["text_primary"], size=10),
            hovertemplate="%{label}<br>₹%{value:,.0f} (%{percent})<extra></extra>",
        )
    )
    fig.add_annotation(
        text=f"<b>{fmt_inr(total_paise, decimals=0)}</b>",
        x=0.5,
        y=0.54,
        showarrow=False,
        font=dict(color=TOKENS["text_primary"], size=15),
    )
    fig.add_annotation(
        text="Total Spend",
        x=0.5,
        y=0.43,
        showarrow=False,
        font=dict(color=TOKENS["text_secondary"], size=11),
    )
    fig.update_layout(
        **_BASE_LAYOUT,
        height=330,
        margin=dict(l=16, r=16, t=20, b=48),
        uniformtext_minsize=10,
        uniformtext_mode="hide",
        showlegend=True,
        legend=dict(
            orientation="h",
            yanchor="top",
            y=-0.05,
            xanchor="center",
            x=0.5,
            font=dict(size=11, color=TOKENS["text_secondary"]),
        ),
    )
    return fig


def plot_forecast_chart(
    historical_daily: List[Tuple[str, int]],
    forecast_30d: List[Dict[str, Any]],
    current_balance: int,
    shortfall: Optional[Dict[str, Any]] = None,
) -> go.Figure:
    """
    30-day cash-flow forecast:
    - Historical balance line
    - Dashed projected line with soft 95% confidence band
    - Amber vertical line on the first shortfall date (if detected)
    """
    fig = go.Figure()

    if historical_daily:
        hist_dates = [h[0] for h in historical_daily]
        hist_balances = []
        running = current_balance - sum(int(h[1]) for h in historical_daily)
        for h in historical_daily:
            running += int(h[1])
            hist_balances.append(from_paise(running))

        fig.add_trace(
            go.Scatter(
                x=hist_dates,
                y=hist_balances,
                name="Historical",
                mode="lines",
                line=dict(color=TOKENS["text_secondary"], width=2),
                hovertemplate="%{x}<br>Balance: ₹%{y:,.0f}<extra></extra>",
            )
        )

    if forecast_30d:
        fc_dates = [f["date"] for f in forecast_30d]
        fc_proj = [from_paise(f["projected_balance"]) for f in forecast_30d]
        fc_upper = [from_paise(f["upper_bound"]) for f in forecast_30d]
        fc_lower = [from_paise(f["lower_bound"]) for f in forecast_30d]

        fig.add_trace(
            go.Scatter(
                x=fc_dates,
                y=fc_upper,
                mode="lines",
                line=dict(width=0),
                showlegend=False,
                hoverinfo="skip",
            )
        )
        fig.add_trace(
            go.Scatter(
                x=fc_dates,
                y=fc_lower,
                name="95% Confidence Band",
                mode="lines",
                line=dict(width=0),
                fill="tonexty",
                fillcolor="rgba(108, 140, 255, 0.14)",
                hoverinfo="skip",
            )
        )
        fig.add_trace(
            go.Scatter(
                x=fc_dates,
                y=fc_proj,
                name="Projected (30d)",
                mode="lines",
                line=dict(color=TOKENS["accent"], width=2.5, dash="dash"),
                hovertemplate="%{x}<br>Projected: ₹%{y:,.0f}<extra></extra>",
            )
        )

    # Zero baseline + amber shortfall vertical marker
    fig.add_hline(y=0, line_dash="dot", line_color="rgba(255,255,255,0.12)", line_width=1)

    if shortfall and shortfall.get("date"):
        sf_date = shortfall["date"]
        fig.add_vline(
            x=sf_date,
            line_width=2,
            line_dash="solid",
            line_color=TOKENS["warning"],
        )
        fig.add_annotation(
            x=sf_date,
            y=1,
            yref="paper",
            text=f"Shortfall ({sf_date})",
            showarrow=False,
            xanchor="left",
            yanchor="top",
            bgcolor="rgba(255, 180, 84, 0.16)",
            bordercolor=TOKENS["warning"],
            font=dict(color=TOKENS["warning"], size=11),
        )

    fig.update_layout(
        **_BASE_LAYOUT,
        height=340,
        margin=dict(l=12, r=12, t=34, b=12),
        legend=dict(
            orientation="h",
            yanchor="bottom",
            y=1.02,
            xanchor="right",
            x=1,
            font=dict(size=11, color=TOKENS["text_secondary"]),
        ),
    )
    return _apply_axes(fig, show_y_title=False)


def plot_monthly_spending_bar(monthly_summaries: List[Dict[str, Any]]) -> go.Figure:
    """Grouped bar chart of monthly income vs expenses in INR from paise summaries."""
    fig = go.Figure()
    if not monthly_summaries:
        fig.update_layout(**_BASE_LAYOUT, height=280, margin=dict(l=12, r=12, t=24, b=12))
        return _apply_axes(fig, show_y_title=False)

    months = [m["month_year"] for m in monthly_summaries]
    incomes = [from_paise(int(m["income"])) for m in monthly_summaries]
    expenses = [from_paise(int(m["expense"])) for m in monthly_summaries]

    fig.add_trace(
        go.Bar(
            x=months,
            y=incomes,
            name="Income",
            marker=dict(color=TOKENS["positive"]),
            hovertemplate="%{x}<br>Income: ₹%{y:,.0f}<extra></extra>",
        )
    )
    fig.add_trace(
        go.Bar(
            x=months,
            y=expenses,
            name="Expenses",
            marker=dict(color=TOKENS["accent"]),
            hovertemplate="%{x}<br>Expenses: ₹%{y:,.0f}<extra></extra>",
        )
    )
    fig.update_layout(
        **_BASE_LAYOUT,
        barmode="group",
        height=300,
        margin=dict(l=12, r=12, t=32, b=12),
        legend=dict(
            orientation="h",
            yanchor="bottom",
            y=1.02,
            xanchor="right",
            x=1,
            font=dict(size=11, color=TOKENS["text_secondary"]),
        ),
    )
    return _apply_axes(fig, show_y_title=False)
