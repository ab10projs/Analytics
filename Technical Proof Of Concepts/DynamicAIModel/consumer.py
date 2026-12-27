from __future__ import annotations

import json
import threading
from collections import deque

import dash
from dash import Input, Output, State, dcc, html, dash_table
import dash_bootstrap_components as dbc
import plotly.graph_objects as go

import pandas as pd
import polars as pl
import redis
STREAM_NAME = "prediction_model_data"

# ----------------------------------------------------
# Redis
# ----------------------------------------------------
r = redis.Redis(
    host="127.0.0.1",
    port=6379,
    decode_responses=True,
)

# ----------------------------------------------------
# Thread-Safe Shared State
# ----------------------------------------------------
state_lock = threading.Lock()
df_30 = pl.DataFrame()
store = deque(maxlen=50)


def stream_reader():
    print("Stream reader STARTED")
    global store
    global df_30
    last_id = "$"

    while True:
        try:
            messages = r.xread(
                {STREAM_NAME: last_id},
                block=1000,
                count=100
            )
            if not messages:
                continue
            for stream_name, records in messages:
                for msg_id, values in records:
                    last_id = msg_id
                    rows = json.loads(values["data"])
                    df = pl.DataFrame(rows)
                    store.append(df)

                    if len(store) >= 30:
                        df_30 = pl.concat(list(store)[:30], how="vertical")
                        for _ in range(30):
                            store.popleft()
                    if df_30.shape[0]>0:
                        print(df_30.head())
                    else:
                        print("df_30 not having values")



        except Exception as e:
            print("Stream reader ERROR:", e)
            break


reader_thread = threading.Thread(
    target=stream_reader,
    daemon=False
)


# ----------------------------------------------------
# Dash App
# ----------------------------------------------------
app = dash.Dash(
    __name__,
    external_stylesheets=[dbc.themes.BOOTSTRAP],
)


app.layout = html.Div(
    style={
        "backgroundColor": "#ffffff",
        "minHeight": "100vh",  # Ensures it covers the full screen height
        "padding": "20px",
    },
    children=[
    dbc.Row(
        dbc.Col([
            html.H3("Dynamic Model Update", className="text-center"),
            html.Div(id="df-shape"),
            html.P([html.B("Background: "), """  The company performs an industrial process in which metalic parts are joint in extreme temperature and 
humidity. There are two main ingradiants (coreGlu and binder),which are procured from multiple vendors
and hence the exact chemical property of these ingradiants is not assumed to be fixed. There is impact
of external factors like temperature and relative humidity. The company perfoms processing of these 
indradiants and mix the material at different rpms and different time as this process also impacts the 
bonding strength of adhesive. Past data has shown that the strength of adhesive ranges from 3.45 to 6.6
pounds/sq inch. The industrial process requires the bond strength to be >5.2 pounds/sq inch to be acceptable.
lesser strength than this will cause the parts to fail, and hence not acceptable. A stronger material than 6.2
becomes very expensive."""
                    ], style={"fontFamily": "Arial, sans-serif","fontSize": "12px",}),
            html.P( [html.B("Objective: "),
            html.P("""A) Alert when strength is not in desirable range. B) Automatically suggest new equation.
            C) Suggestions from Agentic AI. D) Interactions with AI""")], style={"fontFamily": "Arial, sans-serif","fontSize": "12px",})

        ], width=12)
    ),
    dcc.Interval(
        id="interval-component",
        interval=700,
        n_intervals=0
    )
])

@app.callback(
    Output("df-shape", "children"),
    Input("interval-component", "n_intervals")
)
def update_shape(n):
    return f"Number of rows: {df_30.row(0)}"




if __name__ == "__main__":
    reader_thread.start()
    app.run(debug=True, use_reloader=False)

