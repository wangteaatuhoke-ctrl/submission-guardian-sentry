"""Smoke test: send ONE agent trace to Sentry and prove it lands.

Reads DSN from a .env file next to this script (SENTRY_DSN=...).
The DSN never appears in chat or logs. It carries no token numbers at all:
usage only ever comes from a real model response.

Sentry Python SDK 3.x API: sentry_sdk.start_span(name=..., attributes=...)
(start_transaction / set_data were removed in SDK 3).
"""
import os
import time

import sentry_sdk

here = os.path.dirname(os.path.abspath(__file__))
dsn = None
env_path = os.path.join(here, ".env")
if os.path.exists(env_path):
    for line in open(env_path, encoding="utf-8"):
        line = line.strip()
        if line.startswith("SENTRY_DSN="):
            dsn = line.split("=", 1)[1].strip()
dsn = dsn or os.environ.get("SENTRY_DSN")
if not dsn:
    raise SystemExit("SENTRY_DSN tidak ditemukan di .env")

sentry_sdk.init(dsn=dsn, traces_sample_rate=1.0, environment="smoke-test")

with sentry_sdk.start_span(
    name="submission-guardian smoke",
    attributes={
        "sentry.op": "gen_ai.invoke_agent",
        "gen_ai.agent.name": "submission-guardian",
    },
):
    with sentry_sdk.start_span(
        name="chat smoke-model",
        attributes={
            "sentry.op": "gen_ai.chat",
            "gen_ai.request.model": "smoke-model",
        },
    ):
        time.sleep(0.2)
    with sentry_sdk.start_span(
        name="execute_tool check_submission",
        attributes={
            "sentry.op": "gen_ai.execute_tool",
            "gen_ai.tool.name": "check_submission",
            "draft": True,
            "submission.submitted": False,
        },
    ):
        time.sleep(0.1)

sentry_sdk.flush(timeout=10)
print("SMOKE TRACE TERKIRIM - cek Sentry Dashboards > AI Agents / Traces")
