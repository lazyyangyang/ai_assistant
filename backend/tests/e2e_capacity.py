"""Timing probes for the isolated Windows browser capacity fixture."""
import asyncio
import time
from contextvars import ContextVar

import aiosqlite
from sqlalchemy import event

from app.database import engine
from app import deps

timings = ContextVar("history_timings", default=None)


def install_auth_probe():
    decode = deps.decode_access_claims

    def timed_decode(token):
        trace = timings.get()
        if trace is None:
            return decode(token)
        start = time.perf_counter()
        try:
            return decode(token)
        finally:
            trace["decoded_at"] = time.perf_counter()
            trace["jwt"] = (trace["decoded_at"] - start) * 1000

    deps.decode_access_claims = timed_decode

    # E2E-only instrumentation: separate SQLite worker execution from dispatch
    # and resuming the API coroutine. No SQL values or arguments are logged.
    execute = aiosqlite.Connection._execute

    async def timed_execute(connection, fn, *args, **kwargs):
        trace = timings.get()
        if trace is None or not trace.get("in_sql"):
            return await execute(connection, fn, *args, **kwargs)
        submitted = time.perf_counter()

        def measured():
            started = time.perf_counter()
            result = fn(*args, **kwargs)
            return result, started, time.perf_counter()

        result, started, ended = await execute(connection, measured)
        trace["dispatch"] += (started - submitted) * 1000
        trace["sqlite"] += (ended - started) * 1000
        trace["resume"] += (time.perf_counter() - ended) * 1000
        return result

    aiosqlite.Connection._execute = timed_execute


@event.listens_for(engine.sync_engine, "checkout")
def on_checkout(connection, record, proxy):
    trace = timings.get()
    if trace is not None and "decoded_at" in trace:
        trace["connection"] = (time.perf_counter() - trace["decoded_at"]) * 1000


@event.listens_for(engine.sync_engine, "before_cursor_execute")
def before_sql(conn, cursor, statement, parameters, context, executemany):
    if timings.get() is not None:
        timings.get()["in_sql"] = True
        context.history_start = time.perf_counter()


@event.listens_for(engine.sync_engine, "after_cursor_execute")
def after_sql(conn, cursor, statement, parameters, context, executemany):
    trace = timings.get()
    if trace is not None:
        trace["in_sql"] = False
        stage = "history" if "chat_sessions" in statement.lower() else "auth_sql"
        trace[stage] += (time.perf_counter() - context.history_start) * 1000


loop_lag_ms = 0.0


async def sample_capacity():
    global loop_lag_ms
    while True:
        start = time.perf_counter()
        await asyncio.sleep(0.02)
        loop_lag_ms = max(0, (time.perf_counter() - start) * 1000 - 20)


class HistoryTiming:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"] != "/api/chat/sessions":
            return await self.app(scope, receive, send)
        start = time.perf_counter()

        trace = dict.fromkeys(("connection", "auth_sql", "jwt", "history", "dispatch", "sqlite", "resume"), 0)
        token = timings.set(trace)

        async def timed_send(message):
            if message["type"] == "http.response.start":
                for key in ("connection", "auth_sql", "jwt", "history", "dispatch", "sqlite", "resume"):
                    value = trace[key]
                    message["headers"].append((f"x-e2e-{key}-ms".encode(), f"{value:.3f}".encode()))
                for name, value in [(b"x-e2e-api-ms", (time.perf_counter() - start) * 1000),
                                    (b"x-e2e-loop-lag-ms", loop_lag_ms)]:
                    message["headers"].append((name, f"{value:.3f}".encode()))
            await send(message)

        try:
            await self.app(scope, receive, timed_send)
        finally:
            timings.reset(token)
