from __future__ import annotations

import json
import threading
from collections import deque

import dash
from dash import Input, Output, State, dcc, html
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





if __name__ == "__main__":
    reader_thread.start()
    print("Thread started")

