# Submission Guardian

All green, still a draft: my agent said "done" at 2 of 5 steps.

This small agent answers one question: *is my hackathon submission actually
submitted?* I built it during the Sentry Agent Tracing Challenge after a real
near-miss on 4 December 2026. A reminder email revealed that a submission was
still a draft, at 2 of 5 steps, five days before its deadline. The field work
around it was complete and carefully tracked. The submission status was not.

## What the trace shows

- In the main `draft_looks_done` scenario, **v1** calls `check_activity` and
  `check_submission`, asks the model to summarise only the activity, and
  concludes `done` in code. The ignored
  `{"status": "draft", "steps_done": 2, "steps_total": 5,
  "submitted_id": null, "deadline_days_left": 5}` sits in the neighbouring
  tool span.
- **v2** checks the submission before it calls the model. For a draft, it
  writes the finalisation reminder first, forms the code-level verdict, and
  only then asks the model to explain that verdict in one sentence.

Code decides the status. The v1 model summarises the activity; the v2 model
explains the gate verdict. Neither chooses the tools or the verdict.

## Scenarios

| Scenario | Purpose |
|---|---|
| `draft_looks_done` | The December scene. v1 is wrong, v2 is correct. |
| `really_submitted` | Positive control. v2 must say submitted. |
| `no_activity_draft` | Negative control. Both versions must refuse. |

## Recorded evidence

`evidence/runs.json` contains the six non-mock runs used in the article: one
run per version and scenario, with the model text, token usage, latency, cost,
trace ID, conversation ID, and reminder record where one was written.
`evidence/reminders.json` contains the two draft reminders from that run.

You can rebuild the article's results table without a model, a Sentry account,
or any third-party package:

```bash
python3 report.py evidence/runs.json
```

Before printing, `report.py` checks the exact six scenario/version cells,
expected correctness, mock flags, numeric usage, trace IDs and model text, unique
traces, one conversation per scenario, and whether the draft reminders are
present and the submitted control has none. It refuses the table if any of
those checks fail.

These six runs are evidence for this trace story, not a benchmark. There is
one run per version and scenario. The fixtures are synthetic, the tool order
is fixed in code, and the stored provider usage has no separate reasoning-token
breakdown.

## Tracing

The code uses Sentry Python SDK 3.x with manual `gen_ai.*` spans.
`gen_ai.invoke_agent` records the question, code-level verdict, and
`app.correct`. `gen_ai.execute_tool` records each tool name, the arguments the
code passes to Sentry, and the tool result. A real `gen_ai.chat` call records
the system instructions, input and output messages, token usage, latency,
finish reason, and cost.

With a DSN and the SDK configured, each run gets its own trace through
`sentry_sdk.new_trace()`. The v1 and v2
runs of a scenario share a conversation ID. The fixtures contain no personal
data, which is why prompts and tool results are recorded.

## Run it again

```bash
pip install -r requirements.txt
python3 agent.py --check
python3 agent.py
python3 report.py
```

`--check` makes no network call and prints no secret values. A full run writes
new local `runs.json` and `reminders.json` files; it does not overwrite the
recorded files in `evidence/`.

`SENTRY_DSN` and `OPENROUTER_API_KEY` come from the environment or a `.env`
file next to the script. The recorded run used
`meta/muse-ember-1.1:free` through OpenRouter, which is also the code default.
Model availability can change. To use another model, set `MODEL_NAME` in the
process environment before starting Python; the code reads it at import time,
so putting `MODEL_NAME` only in `.env` will not change the model.

By default, a real model run refuses to start without a DSN and the Sentry SDK.
It retries a transient 5xx, network error, or timeout once. It does not retry
429 or other 4xx responses.

For the offline tests:

```bash
pip install -r requirements-dev.txt
python3 -m pytest -q
```

Without an API key, the tests use a mock model. The mock records no token
usage, refuses to run while a DSN is configured, and `report.py` refuses mock
evidence unless you explicitly ask for a clearly stamped shape test.

`smoke_trace.py` sends one span tree to check that traces reach Sentry. It
carries no token numbers.

## AI disclosure

The December near-miss and the direction are mine. Muse helped build the
agent, compare the traces, and draft the article and this README. The scenarios
are synthetic. The model calls and token usage in `evidence/` are real, and no
mock test number is presented as a result.
