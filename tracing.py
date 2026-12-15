"""Sentry Agent Tracing wiring — activated by SENTRY_DSN.

Without a DSN spans are recorded locally so tests run offline.
With a DSN the same calls emit gen_ai.* spans to Sentry.
DSN comes from the environment only, never from chat or logs.

Sentry Python SDK 3.x API: sentry_sdk.start_span(name=..., attributes=...)
(start_transaction / span.set_data were removed in SDK 3; verified
10 Dec 2026 against sentry-sdk 3.0.2).
"""
import os
from contextlib import contextmanager

try:
    import sentry_sdk
except ImportError:
    sentry_sdk = None

local_spans = []
_stack = []
_initialised = False


def init():
    global _initialised
    dsn = os.environ.get("SENTRY_DSN")
    if dsn and sentry_sdk and not _initialised:
        sentry_sdk.init(dsn=dsn, traces_sample_rate=1.0)
        _initialised = True
    return _initialised


@contextmanager
def span(name, op, attrs=None):
    """One nested span; children started inside nest under it."""
    attrs = {k: v for k, v in (attrs or {}).items() if v is not None}
    record = {"name": name, "op": op, "attrs": dict(attrs)}
    local_spans.append(record)
    _stack.append(record)
    try:
        if init():
            with sentry_sdk.start_span(
                name=name, attributes={"sentry.op": op, **attrs}
            ) as current:
                yield current
        else:
            yield None
    finally:
        _stack.pop()


def set_current_attributes(attrs):
    """Attach late-known attributes (real token usage, verdict) to the
    innermost open span."""
    clean = {k: v for k, v in attrs.items() if v is not None}
    if _stack:
        _stack[-1]["attrs"].update(clean)
    if init():
        current = sentry_sdk.get_current_span()
        if current is not None:
            for key, value in clean.items():
                current.set_attribute(key, value)


def emit_span(name, op, attrs):
    with span(name, op, attrs):
        pass


def flush(timeout=10):
    if _initialised and sentry_sdk:
        sentry_sdk.flush(timeout=timeout)


def new_trace(conversation_id=None):
    """Force the next span into its own trace (SDK 3.0.2 sentry_sdk.new_trace,
    verified in sentry_sdk/api.py) and optionally tag the scope with a
    gen_ai conversation id (scope.set_conversation_id; traces.py reads it
    onto gen_ai spans). Without this, sequential agent runs in one process
    share one propagation context and land in a single trace — exactly what
    the 10 Dec 2026 run showed (v1+v2 in trace c9880f5a, 10 spans)."""
    if init():
        sentry_sdk.new_trace()
        if conversation_id:
            sentry_sdk.get_current_scope().set_conversation_id(conversation_id)


def current_trace_id():
    """Trace id of the innermost open Sentry span, or None offline.

    Recorded into runs.json so every screenshot in the post can be labelled
    with the exact trace it came from, without copying ids by hand."""
    if init():
        current = sentry_sdk.get_current_span()
        if current is not None:
            return current.trace_id
    return None
