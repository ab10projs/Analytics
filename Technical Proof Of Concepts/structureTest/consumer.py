from __future__ import annotations

# celery -A consumer.celery_app worker --loglevel=INFO --pool=threads --concurrency=4

import json
import sys
import threading
import time
from collections import deque

from celery import Celery
import dash
from dash import Input, Output, State, dcc, html
import dash_bootstrap_components as dbc
import plotly.graph_objects as go
import polars as pl
import redis

from config import CLAUDE_MODEL, MAX_TOKENS, client as anthropic_client

STREAM_NAME = "stocks_stream"
MAX_HISTORY = 400
MOVING_AVG_WINDOW = 10

TRACKED_SCRIPS = ("ICICIBANK", "BHEL")

# ----------------------------------------------------
# Celery App (async running-average tasks)
# ----------------------------------------------------
CELERY_BROKER = "redis://127.0.0.1:6379/0"
CELERY_BACKEND = "redis://127.0.0.1:6379/0"

celery_app = Celery("consumer", broker=CELERY_BROKER, backend=CELERY_BACKEND)



# if sys.platform == "win32":
#     celery_app.conf.worker_pool = "threads"
#     celery_app.conf.worker_concurrency = 4


@celery_app.task(name="running_avg_icici")
def running_avg_icici(new_close: float, prev_sum: float, prev_count: int) -> dict:
    """Incrementally compute ICICI running average from each new Redis row."""
    new_sum = prev_sum + float(new_close)
    new_count = prev_count + 1
    return {
        "func": "running_avg_icici",
        "symbol": "ICICIBANK",
        "latest_close": float(new_close),
        "sum": new_sum,
        "count": new_count,
        "running_avg": round(new_sum / new_count, 4),
    }


@celery_app.task(name="running_avg_bhel")
def running_avg_bhel(new_close: float, prev_sum: float, prev_count: int) -> dict:
    """Incrementally compute BHEL running average from each new Redis row."""
    new_sum = prev_sum + float(new_close)
    new_count = prev_count + 1
    return {
        "func": "running_avg_bhel",
        "symbol": "BHEL",
        "latest_close": float(new_close),
        "sum": new_sum,
        "count": new_count,
        "running_avg": round(new_sum / new_count, 4),
    }


# ----------------------------------------------------
# Redis
# ----------------------------------------------------
r = redis.Redis(
    host="localhost",
    port=6379,
    decode_responses=True,
)

# ----------------------------------------------------
# Thread-Safe Shared State
# ----------------------------------------------------
state_lock = threading.Lock()
latest_df: pl.DataFrame | None = None
last10_returns: deque[pl.DataFrame] = deque(maxlen=MOVING_AVG_WINDOW)
scrip_history: dict[str, dict[str, deque]] = {
    sym: {"dates": deque(maxlen=MAX_HISTORY), "closes": deque(maxlen=MAX_HISTORY)}
    for sym in TRACKED_SCRIPS
}

# Running-average state updated by the two Celery tasks when both complete
running_avg_state: dict[str, dict] = {
    "ICICIBANK": {"sum": 0.0, "count": 0, "running_avg": None, "latest_close": None, "latest_date": None},
    "BHEL": {"sum": 0.0, "count": 0, "running_avg": None, "latest_close": None, "latest_date": None},
}
running_avg_history: deque[dict] = deque(maxlen=MAX_HISTORY)

data_version = 0


# ----------------------------------------------------
# Stream Reader Thread
# ----------------------------------------------------
def stream_reader() -> None:
    global latest_df, data_version

    last_id = "$"

    while True:
        messages = r.xread({STREAM_NAME: last_id}, block=100)
        if not messages:
            continue

        for _stream_name, records in messages:
            for msg_id, values in records:
                last_id = msg_id
                rows = json.loads(values["data"])
                df = pl.DataFrame(rows).with_columns(
                    (
                        (pl.col("CLOSE_PRICE") - pl.col("PREV_CLOSE"))
                        / pl.col("PREV_CLOSE")
                    ).alias("percentChange")
                )

                returns_slice = df.select(["SYMBOL", "percentChange"])

                # Extract tracked symbols once per batch
                tracked_rows = list(
                    df.filter(pl.col("SYMBOL").is_in(TRACKED_SCRIPS))
                    .select(["SYMBOL", "DATE1", "CLOSE_PRICE"])
                    .iter_rows()
                )

                new_icici_close = None
                new_bhel_close = None
                batch_date = None
                for sym, dt, close in tracked_rows:
                    batch_date = str(dt)
                    if sym == "ICICIBANK":
                        new_icici_close = float(close)
                    elif sym == "BHEL":
                        new_bhel_close = float(close)

                # Update chart state immediately
                with state_lock:
                    latest_df = df
                    last10_returns.append(returns_slice)
                    for sym, dt, close in tracked_rows:
                        scrip_history[sym]["dates"].append(dt)
                        scrip_history[sym]["closes"].append(close)
                    icici_prev_sum = running_avg_state["ICICIBANK"]["sum"]
                    icici_prev_count = running_avg_state["ICICIBANK"]["count"]
                    bhel_prev_sum = running_avg_state["BHEL"]["sum"]
                    bhel_prev_count = running_avg_state["BHEL"]["count"]
                    data_version += 1

                # Dispatch both Celery tasks asynchronously for the new Redis row
                if new_icici_close is not None and new_bhel_close is not None:
                    res_icici = running_avg_icici.delay(
                        new_icici_close, icici_prev_sum, icici_prev_count
                    )
                    res_bhel = running_avg_bhel.delay(
                        new_bhel_close, bhel_prev_sum, bhel_prev_count
                    )

                    # Wait until BOTH Celery tasks finish processing
                    while not (res_icici.ready() and res_bhel.ready()):
                        time.sleep(0.01)

                    icici_result = res_icici.get()
                    bhel_result = res_bhel.get()

                    # print(f"[{batch_date}] Both Celery tasks completed:")
                    # print("  ICICI:", icici_result)
                    # print("  BHEL :", bhel_result)

                    with state_lock:
                        running_avg_state["ICICIBANK"] = {
                            "sum": icici_result["sum"],
                            "count": icici_result["count"],
                            "running_avg": icici_result["running_avg"],
                            "latest_close": icici_result["latest_close"],
                            "latest_date": batch_date,
                        }
                        running_avg_state["BHEL"] = {
                            "sum": bhel_result["sum"],
                            "count": bhel_result["count"],
                            "running_avg": bhel_result["running_avg"],
                            "latest_close": bhel_result["latest_close"],
                            "latest_date": batch_date,
                        }
                        running_avg_history.append(
                            {
                                "date": batch_date,
                                "ICICIBANK": {
                                    "close": icici_result["latest_close"],
                                    "running_avg": icici_result["running_avg"],
                                },
                                "BHEL": {
                                    "close": bhel_result["latest_close"],
                                    "running_avg": bhel_result["running_avg"],
                                },
                            }
                        )


# ----------------------------------------------------
# Dash App
# ----------------------------------------------------
app = dash.Dash(
    __name__,
    external_stylesheets=[dbc.themes.BOOTSTRAP],
)

GREEN_SCALE = [
    [0.0, "#81C784"],
    [0.3, "#66BB6A"],
    [0.6, "#43A047"],
    [1.0, "#1B5E20"],
]

RED_SCALE = [
    [0.0, "#EF9A9A"],
    [0.3, "#E57373"],
    [0.6, "#EF5350"],
    [1.0, "#B71C1C"],
]

app.layout = html.Div(
    [
        dbc.Row(
            dbc.Col(
                html.H3("Near Realtime Data Analytics", className="text-center"),
                width=12,
            )
        ),
        dbc.Container(
            fluid=True,
            className="p-3",
            children=[
                dbc.Container(
                    [
                        dbc.Row(
                            [
                                dbc.Col(
                                    dcc.Graph(id="scatter-chart", style={"height": "250px"}),
                                    width=3,
                                ),
                                dbc.Col(
                                    dcc.Graph(id="bar1", style={"height": "250px"}),
                                    width=3,
                                ),
                                dbc.Col(
                                    dcc.Graph(id="bar2", style={"height": "250px"}),
                                    width=3,
                                ),
                                dbc.Col(
                                    dcc.Graph(id="bar3", style={"height": "250px"}),
                                    width=3,
                                ),
                            ]
                        ),
                        dbc.Row(
                            [
                                dbc.Col(
                                    [
                                        html.P(" "),
                                        html.P("Business Case:"),
                                        html.Ul(
                                            [
                                                html.Li("Better decision-making"),
                                                html.Li("Proactive approach"),
                                                html.Li("Competitive Advantage"),
                                                html.Li("Greater Operational Efficiency"),
                                            ],
                                            style={"fontSize": "80%"},
                                        ),
                                    ],
                                    width=3,
                                ),
                                dbc.Col(
                                    [
                                        html.P(" "),
                                        html.P("Technical Considerations Required:"),
                                        html.Ul(
                                            [
                                                html.Li("Asynchronous data ingestion"),
                                                html.Li("Vectorized dataframe processing"),
                                                html.Li("Thread-safe shared memory"),
                                                html.Li("Fault-tolerant Redis buffering"),
                                                html.Li("Efficient in-memory analytics"),
                                            ],
                                            style={"fontSize": "80%"},
                                        ),
                                    ],
                                    width=3,
                                ),
                                dbc.Col(
                                    dcc.Graph(id="fig5", style={"height": "250px"}),
                                    width=3,
                                ),
                                dbc.Col(
                                    dcc.Graph(id="fig6", style={"height": "250px"}),
                                    width=3,
                                ),
                            ]
                        ),
                        dbc.Row(
                            dbc.Col(
                                dbc.Card(
                                    dbc.CardBody(
                                        [
                                            html.H5(
                                                "Ask AI Agent (ICICI & BHEL Celery Running Averages)",
                                                className="card-title",
                                            ),
                                            dbc.InputGroup(
                                                [
                                                    dbc.Input(
                                                        id="agent-question",
                                                        type="text",
                                                        placeholder="Ask an investment question about ICICI and BHEL running averages...",
                                                    ),
                                                    dbc.Button(
                                                        "Submit",
                                                        id="ask-agent-btn",
                                                        color="primary",
                                                        n_clicks=0,
                                                    ),
                                                ],
                                                className="mb-3",
                                            ),
                                            dcc.Loading(
                                                html.Div(
                                                    id="agent-answer",
                                                    style={"whiteSpace": "pre-wrap", "fontSize": "95%"},
                                                )
                                            ),
                                        ]
                                    ),
                                    className="mt-3",
                                ),
                                width=12,
                            )
                        ),
                    ]
                )
            ],
        ),
        dcc.Store(id="rendered-version", data=0),
        dcc.Interval(id="interval-component", interval=700, n_intervals=0),
    ]
)


def _build_scrip_figure(title: str, dates: list, closes: list) -> go.Figure:
    fig = go.Figure(
        go.Scatter(
            x=dates,
            y=closes,
            mode="markers",
            marker=dict(
                size=2,
                color=closes,
                colorscale="Viridis",
                opacity=0.8,
                line=dict(width=0.8),
            ),
            name=title,
        )
    )
    fig.update_layout(
        title={
            "text": title,
            "font": {"family": "Arial", "size": 14},
            "x": 0.5,
            "xanchor": "center",
        },
        yaxis_title="Price",
        hovermode="x unified",
        template="plotly_white",
    )
    return fig


@app.callback(
    Output("scatter-chart", "figure"),
    Output("bar1", "figure"),
    Output("bar2", "figure"),
    Output("bar3", "figure"),
    Output("fig5", "figure"),
    Output("fig6", "figure"),
    Output("rendered-version", "data"),
    Input("interval-component", "n_intervals"),
    State("rendered-version", "data"),
)
def update_charts(_n_intervals, rendered_version):
    with state_lock:
        current_version = data_version
        if current_version == 0 or current_version == rendered_version:
            return (dash.no_update,) * 7

        df = latest_df
        window_frames = list(last10_returns)
        icici_dates = list(scrip_history["ICICIBANK"]["dates"])
        icici_closes = list(scrip_history["ICICIBANK"]["closes"])
        bhel_dates = list(scrip_history["BHEL"]["dates"])
        bhel_closes = list(scrip_history["BHEL"]["closes"])

    # Top 5 gainers and losers via top_k / bottom_k (avoids full sort)
    df_top_gainers = df.top_k(5, by="percentChange")
    df_top_losers = df.bottom_k(5, by="percentChange")

    # True 10-batch moving average across the last 10 days
    df_top_mv_avg = (
        pl.concat(window_frames, how="vertical_relaxed")
        .group_by("SYMBOL")
        .agg(pl.col("percentChange").mean().alias("AvgLastTen"))
        .top_k(5, by="AvgLastTen")
    )

    # Fig 1: Live scatter of all stocks
    symbols = df["SYMBOL"].to_list()
    closes = df["CLOSE_PRICE"].to_list()
    fig1 = go.Figure(
        go.Scattergl(
            x=symbols,
            y=closes,
            mode="markers",
            marker=dict(
                size=1,
                color=closes,
                colorscale="Viridis",
                opacity=0.8,
                line=dict(width=0.8),
            ),
        )
    )
    fig1.update_yaxes(range=[0, 500])
    fig1.update_xaxes(tickfont=dict(size=1))
    fig1.update_layout(
        title=dict(xanchor="center", x=0.5),
        xaxis=dict(tickangle=-45, title="Stocks", gridcolor="white"),
        yaxis=dict(
            title="Live Stock Prices",
            showgrid=True,
            gridcolor="white",
            gridwidth=1,
        ),
        paper_bgcolor="white",
        plot_bgcolor="white",
        margin=dict(l=20, r=20, t=30, b=20),
        template="plotly_white",
    )

    # Fig 2: Top Advancing Stocks
    gainer_pcts = df_top_gainers["percentChange"].to_list()
    fig2 = go.Figure(
        go.Bar(
            x=df_top_gainers["SYMBOL"].to_list(),
            y=gainer_pcts,
            name="Top Gainers",
            marker=dict(color=gainer_pcts, colorscale=GREEN_SCALE),
        )
    )
    fig2.update_layout(
        title="Top Advancing Stocks",
        yaxis_title="Percent Change",
        template="plotly_white",
        xaxis=dict(tickangle=45, tickfont=dict(size=10)),
    )

    # Fig 3: Top Declining Stocks
    loser_pcts = df_top_losers["percentChange"].to_list()
    fig3 = go.Figure(
        go.Bar(
            x=df_top_losers["SYMBOL"].to_list(),
            y=loser_pcts,
            name="Top Losers",
            marker=dict(color=loser_pcts, colorscale=RED_SCALE),
        )
    )
    fig3.update_layout(
        title="Top Declining Stocks",
        yaxis_title="Percent Change",
        template="plotly_white",
        xaxis=dict(tickangle=45, tickfont=dict(size=10)),
    )

    # Fig 4: Top 10-Day Moving Average
    mv_avg_vals = df_top_mv_avg["AvgLastTen"].to_list()
    fig4 = go.Figure(
        go.Bar(
            x=df_top_mv_avg["SYMBOL"].to_list(),
            y=mv_avg_vals,
            name="10MvAvg",
            marker_color=mv_avg_vals,
        )
    )
    fig4.update_layout(
        title="Top Moving Average",
        yaxis_title="Moving Avg",
        template="plotly_white",
        xaxis=dict(tickangle=45, tickfont=dict(size=10)),
    )

    # Fig 5 & Fig 6: Tracked scrips from pre-extracted deques
    fig5 = _build_scrip_figure("ICICI", icici_dates, icici_closes)
    fig6 = _build_scrip_figure("BHEL", bhel_dates, bhel_closes)

    return fig1, fig2, fig3, fig4, fig5, fig6, current_version


def build_running_avg_json(
    latest_state: dict[str, dict],
    history: list[dict],
) -> str:
    """Package Celery-computed ICICI and BHEL running averages into JSON for the AI agent."""
    return json.dumps(
        {
            "latest": {
                "ICICIBANK": {
                    "date": latest_state["ICICIBANK"]["latest_date"],
                    "latest_close": latest_state["ICICIBANK"]["latest_close"],
                    "running_avg": latest_state["ICICIBANK"]["running_avg"],
                    "samples": latest_state["ICICIBANK"]["count"],
                },
                "BHEL": {
                    "date": latest_state["BHEL"]["latest_date"],
                    "latest_close": latest_state["BHEL"]["latest_close"],
                    "running_avg": latest_state["BHEL"]["running_avg"],
                    "samples": latest_state["BHEL"]["count"],
                },
            },
            "history": history,
        }
    )


@app.callback(
    Output("agent-answer", "children"),
    Input("ask-agent-btn", "n_clicks"),
    State("agent-question", "value"),
    prevent_initial_call=True,
)
def ask_agent(_n_clicks, question):
    if not question or not question.strip():
        return "Please enter a question before submitting."

    with state_lock:
        state_snapshot = {
            "ICICIBANK": dict(running_avg_state["ICICIBANK"]),
            "BHEL": dict(running_avg_state["BHEL"]),
        }
        history_snapshot = list(running_avg_history)

    if not history_snapshot:
        return (
            "No Celery running-average results yet. Make sure the Celery worker "
            "and producer1.py are both running, then try again."
        )

    running_avg_json = build_running_avg_json(state_snapshot, history_snapshot)
    print("----------------running_avg_json----------------", flush=True)
    print(running_avg_json, flush=True)
    print("----------------running_avg_json----------------", flush=True)

    try:
        response = anthropic_client.messages.create(
            model=CLAUDE_MODEL,
            max_tokens=MAX_TOKENS,
            system=(
                "You are a concise investment analysis assistant. Answer investment-related "
                "questions (such as trends, momentum, performance comparison, and "
                "risk/return observations) using ONLY the provided JSON containing "
                "Celery-computed running averages and close prices for ICICIBANK (ICICI) "
                "and BHEL. If the user's question is not about investing or this ICICI and "
                "BHEL running-average JSON data, refuse and reply: "
                "'I can only answer investment questions related to the ICICI and BHEL running average data.'"
            ),
            messages=[
                {
                    "role": "user",
                    "content": (
                        f"ICICI and BHEL Running Average JSON:\n{running_avg_json}\n\n"
                        f"Question: {question.strip()}"
                    ),
                }
            ],
        )
        text_parts = [
            block.text
            for block in response.content
            if getattr(block, "type", None) == "text"
        ]
        return "\n".join(text_parts) if text_parts else "No text response returned."
    except Exception as exc:
        return f"Error calling Anthropic API: {exc}"


if __name__ == "__main__":
    threading.Thread(target=stream_reader, daemon=True).start()
    app.run(debug=True, use_reloader=False)