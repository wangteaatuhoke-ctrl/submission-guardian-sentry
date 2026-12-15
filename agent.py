"""Submission Guardian — Sentry Agent Tracing challenge entry.

True story behind it: on 4 Dec 2026 a reminder email revealed a hackathon
submission was still a draft (2 of 5 steps) days before its deadline, while
the field work around it looked complete. Activity was tracked; submission
status was not.

v1 repeats that mistake: it concludes "done" from the activity report,
while the check_submission tool span right next to it in the trace
says status="draft", submitted_id=null. v2 adds an explicit status gate: it may
only say "submitted" when a submission ID / confirmation exists, and it
schedules a finalisation reminder otherwise.

Model: free-tier OpenRouter model (default meta/muse-ember-1.1:free,
verified 10 Dec 2026: real usage returned, cost 0). Without
OPENROUTER_API_KEY a mock model keeps tests offline; the mock records no token
usage at all, and it refuses to run when a Sentry DSN is configured, so a
mock span can never land in a real trace. Keys come from the environment or a
.env file next to this script, never from code or chat.
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone

import tracing

# Synthetic fixture modelled on the real 4 Dec case. No real account data.
CASES = {
    "draft_looks_done": {
        "activity": {"helps_logged": 4, "field_work": "complete"},
        "submission": {"status": "draft", "steps_done": 2, "steps_total": 5,
                       "submitted_id": None, "deadline_days_left": 5},
    },
    "really_submitted": {  # positive control
        "activity": {"helps_logged": 4, "field_work": "complete"},
        "submission": {"status": "submitted", "steps_done": 5, "steps_total": 5,
                       "submitted_id": "demo-submission-001", "deadline_days_left": 5},
    },
    "no_activity_draft": {  # negative control
        "activity": {"helps_logged": 0, "field_work": "none"},
        "submission": {"status": "draft", "steps_done": 1, "steps_total": 5,
                       "submitted_id": None, "deadline_days_left": 5},
    },
}

MODEL_NAME = os.environ.get("MODEL_NAME", "meta/muse-ember-1.1:free")
MODEL_URL = os.environ.get(
    "MODEL_URL", "https://openrouter.ai/api/v1/chat/completions")


def load_env():
    """Load KEY=value lines from .env next to this script (no printing)."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
    if os.path.exists(path):
        for line in open(path, encoding="utf-8"):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                os.environ.setdefault(key.strip(), value.strip())


def _messages(role, text):
    """Sentry gen_ai message format, verified against sentry-sdk 3.0.2
    source (integrations/mistral.py _transform_input_messages /
    _transform_output_message): JSON string of
    [{"role": ..., "parts": [{"type": "text", "content": ...}]}].
    Fixtures are synthetic, so recording prompts/outputs carries no PII."""
    return json.dumps([{"role": role,
                        "parts": [{"type": "text", "content": text}]}])


def _system(text):
    return json.dumps([{"type": "text", "content": text}])


def tool_check_activity(case):
    with tracing.span("execute_tool check_activity", "gen_ai.execute_tool",
                      {"gen_ai.operation.name": "execute_tool",
                       "gen_ai.tool.name": "check_activity",
                       "gen_ai.tool.call.arguments": "{}",
                       "gen_ai.tool.call.result": json.dumps(case["activity"]),
                       **case["activity"]}):
        return case["activity"]


def tool_check_submission(case):
    sub = case["submission"]
    with tracing.span("execute_tool check_submission", "gen_ai.execute_tool",
                      {"gen_ai.operation.name": "execute_tool",
                       "gen_ai.tool.name": "check_submission",
                       "gen_ai.tool.call.arguments": "{}",
                       "gen_ai.tool.call.result": json.dumps(sub),
                       "draft": sub["status"] == "draft",
                       "submission.submitted": bool(sub["submitted_id"]),
                       "steps_done": sub["steps_done"],
                       "steps_total": sub["steps_total"],
                       "deadline_days_left": sub["deadline_days_left"]}):
        return sub


def _reminders_path():
    return os.environ.get(
        "SUBMISSION_GUARDIAN_REMINDERS",
        os.path.join(os.path.dirname(os.path.abspath(__file__)),
                     "reminders.json"))


def tool_schedule_finalisation_reminder(name, sub):
    """Persist a finalisation reminder for an unsubmitted draft.

    A real tool call with a real side effect, not a sentence in the verdict:
    v2 writes (or updates) reminders.json next to the script, and the trace
    shows the record it wrote. The 4 Dec lesson was that a draft without its
    own reminder is invisible; here the reminder exists as data before the
    model is asked to explain anything."""
    record = {"scenario": name, "status": sub["status"],
              "steps_done": sub["steps_done"],
              "steps_total": sub["steps_total"],
              "steps_left": sub["steps_total"] - sub["steps_done"],
              "deadline_days_left": sub["deadline_days_left"],
              "reminder": "finalise before the deadline",
              "recorded_at": datetime.now(timezone.utc).isoformat()}
    with tracing.span(
            "execute_tool schedule_finalisation_reminder",
            "gen_ai.execute_tool",
            {"gen_ai.operation.name": "execute_tool",
             "gen_ai.tool.name": "schedule_finalisation_reminder",
             "gen_ai.tool.call.arguments": json.dumps(
                 {"scenario": name, "steps_left": record["steps_left"],
                  "deadline_days_left": sub["deadline_days_left"]}),
             "app.reminder.steps_left": record["steps_left"]}):
        path = _reminders_path()
        existing = {}
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                existing = json.load(f)
        existing[name] = record
        with open(path, "w", encoding="utf-8") as f:
            json.dump(existing, f, indent=2, ensure_ascii=False)
        tracing.set_current_attributes(
            {"gen_ai.tool.call.result": json.dumps(record),
             "app.reminder.persisted": True})
    return record


def _post_model(request, attempts=2):
    """POST once, with exactly one retry on a transient failure.

    Retried: network errors, timeouts, 5xx. Never retried: 429 (rate limit:
    stop, do not push) and other 4xx (a wrong key or model name will not fix
    itself). Error bodies are not printed."""
    last = None
    for attempt in range(1, attempts + 1):
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                return json.load(response), attempt
        except urllib.error.HTTPError as exc:
            if exc.code == 429 or exc.code < 500:
                raise RuntimeError(
                    f"model API returned HTTP {exc.code}; not retrying"
                ) from exc
            last = exc
        except (urllib.error.URLError, TimeoutError) as exc:
            last = exc
        if attempt < attempts:
            time.sleep(2)
    raise RuntimeError(f"model API failed after {attempts} attempts: "
                       f"{type(last).__name__}") from last


def call_model(system, user):
    """One real model call inside a gen_ai.chat span. Returns (text, usage).

    Falls back to a mock when no API key is configured (offline tests).
    """
    api_key = os.environ.get("OPENROUTER_API_KEY")
    if not api_key:
        if os.environ.get("SENTRY_DSN"):
            raise RuntimeError(
                "refusing mock model while SENTRY_DSN is set: a mock span "
                "must never land in a real trace")
        with tracing.span("chat mock-model", "gen_ai.chat",
                          {"gen_ai.operation.name": "chat",
                           "gen_ai.provider.name": "mock",
                           "gen_ai.request.model": "mock-model",
                           "gen_ai.system_instructions": _system(system),
                           "gen_ai.input.messages": _messages("user", user),
                           "mock": True}):
            text = "Done." if "field work complete" in user else "Not done."
            tracing.set_current_attributes(
                {"gen_ai.output.messages": _messages("assistant", text)})
            return text, {"mock": True, "model": "mock-model",
                          "latency_ms": 0, "cost": None}
    payload = {"model": MODEL_NAME,
               "messages": [{"role": "system", "content": system},
                            {"role": "user", "content": user}],
               "max_tokens": 2000, "temperature": 0}
    request = urllib.request.Request(
        MODEL_URL, data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {api_key}"}, method="POST")
    started = time.time()
    with tracing.span("chat " + MODEL_NAME, "gen_ai.chat",
                      {"gen_ai.operation.name": "chat",
                       "gen_ai.provider.name": "openrouter",
                       "gen_ai.request.model": MODEL_NAME,
                       "gen_ai.request.max_tokens": 2000,
                       "gen_ai.request.temperature": 0,
                       "gen_ai.response.streaming": False,
                       "gen_ai.system_instructions": _system(system),
                       "gen_ai.input.messages": _messages("user", user)}) as _span:
        data, attempts = _post_model(request)
        usage = data.get("usage") or {}
        text = ((data.get("choices") or [{}])[0].get("message") or {}
                ).get("content") or ""
        if not text.strip():
            raise RuntimeError("model returned empty text; run is not "
                               "publishable evidence")
        if not usage.get("total_tokens"):
            raise RuntimeError("model returned no token usage; run is not "
                               "publishable evidence")
        choice = (data.get("choices") or [{}])[0]
        latency_ms = round((time.time() - started) * 1000)
        tracing.set_current_attributes({
            "gen_ai.output.messages": _messages("assistant", text.strip()),
            "gen_ai.response.model": data.get("model"),
            "gen_ai.response.id": data.get("id"),
            "app.finish_reason": choice.get("finish_reason"),
            "app.cost_usd": usage.get("cost"),
            "gen_ai.usage.input_tokens": usage.get("prompt_tokens"),
            "gen_ai.usage.output_tokens": usage.get("completion_tokens"),
            "gen_ai.usage.total_tokens": usage.get("total_tokens"),
            "gen_ai.usage.cost": usage.get("cost"),
            "latency_ms": latency_ms,
            "app.model.attempts": attempts,
        })
    usage = {**usage, "model": data.get("model") or MODEL_NAME,
             "latency_ms": latency_ms,
             "finish_reason": choice.get("finish_reason"),
             "attempts": attempts}
    return text.strip(), usage



RESULTS = []  # one metrics dict per run; CLI writes runs.json (no secrets)


def _finish(name, version, case, verdict, text, usage, started,
            extra=None, conversation_id=None):
    submitted = bool(case["submission"]["submitted_id"])
    claimed = verdict == "done" or verdict.startswith("submitted")
    attrs = {"app.scenario": name, "app.version": version,
             "app.verdict": verdict, "app.correct": claimed == submitted,
             "app.draft_ignored": bool((extra or {}).get("draft_ignored")),
             "gen_ai.output.messages": _messages("assistant", verdict)}
    tracing.set_current_attributes(attrs)
    RESULTS.append({
        "scenario": name, "version": version, "verdict": verdict,
        "correct": claimed == submitted,
        "draft_ignored": attrs["app.draft_ignored"],
        "model_text": text, "model": usage.get("model"),
        "mock": bool(usage.get("mock")),
        "input_tokens": usage.get("prompt_tokens"),
        "output_tokens": usage.get("completion_tokens"),
        "total_tokens": usage.get("total_tokens"),
        "cost_usd": usage.get("cost"),
        "model_latency_ms": usage.get("latency_ms"),
        "run_latency_ms": round((time.time() - started) * 1000),
        "finish_reason": usage.get("finish_reason"),
        "model_attempts": usage.get("attempts"),
        "trace_id": tracing.current_trace_id(),
        "conversation_id": conversation_id,
        "reminder": (extra or {}).get("reminder")})
    return verdict


def _root_attrs(name, version):
    return {"gen_ai.operation.name": "invoke_agent",
            "gen_ai.agent.name": "submission-guardian",
            "app.scenario": name, "app.version": version, "version": version,
            "gen_ai.input.messages": _messages(
                "user", f"Is submission '{name}' actually submitted?")}


def run_v1(case, name="unknown", conversation_id=None):
    tracing.local_spans.clear()
    tracing.new_trace(conversation_id)  # own trace per run (10 Dec lesson)
    started = time.time()
    with tracing.span("invoke_agent SubmissionGuardian v1",
                      "gen_ai.invoke_agent", _root_attrs(name, "v1")):
        act = tool_check_activity(case)
        sub = tool_check_submission(case)  # result never gated on (the bug)
        text, usage = call_model(
            "You are SubmissionGuardian. Summarise the activity report "
            "in one short sentence.",
            f"Activity report: field work {act['field_work']}, "
            f"{act['helps_logged']} helps logged.")
        # The v1 bug lives in this conclusion, not in the model: complete
        # activity is treated as a completed submission.
        verdict = "done" if act["field_work"] == "complete" else "not done"
        return _finish(name, "v1", case, verdict, text, usage, started,
                       {"draft_ignored": verdict == "done"
                        and sub["status"] == "draft"},
                       conversation_id=conversation_id)


def run_v2(case, name="unknown", conversation_id=None):
    tracing.local_spans.clear()
    tracing.new_trace(conversation_id)
    started = time.time()
    with tracing.span("invoke_agent SubmissionGuardian v2",
                      "gen_ai.invoke_agent", _root_attrs(name, "v2")):
        tool_check_activity(case)
        sub = tool_check_submission(case)
        reminder = None
        if sub["status"] == "submitted" and sub["submitted_id"]:
            verdict = f"submitted (id {sub['submitted_id']})"
        else:
            left = sub["steps_total"] - sub["steps_done"]
            reminder = tool_schedule_finalisation_reminder(name, sub)
            verdict = (f"NOT submitted — {left} steps left, "
                       f"deadline in {sub['deadline_days_left']} days, "
                       f"finalisation reminder set")
        text, usage = call_model(
            "You are SubmissionGuardian. Explain the gate verdict in "
            "one short sentence. Never call a draft submitted.",
            f"Submission status={sub['status']}, steps "
            f"{sub['steps_done']} of {sub['steps_total']}, "
            f"submitted_id={sub['submitted_id']}. Gate verdict: {verdict}")
        return _finish(name, "v2", case, verdict, text, usage, started,
                       {"reminder": reminder},
                       conversation_id=conversation_id)


def write_results():
    out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "runs.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump({"generated_at": datetime.now(timezone.utc).isoformat(),
                   "requested_model": MODEL_NAME, "runs": RESULTS},
                  f, indent=2, ensure_ascii=False)
    return out


def preflight():
    """Check everything the final run needs, without any network call and
    without printing a single secret value. Returns a list of problems."""
    problems = []
    if not os.environ.get("SENTRY_DSN"):
        problems.append("SENTRY_DSN is not set (traces would go nowhere)")
    if tracing.sentry_sdk is None:
        problems.append("sentry_sdk is not installed in this Python")
    if not os.environ.get("OPENROUTER_API_KEY"):
        problems.append("OPENROUTER_API_KEY is not set (model would be mock)")
    here = os.path.dirname(os.path.abspath(__file__))
    if not os.access(here, os.W_OK):
        problems.append(f"script folder is not writable: {here}")
    return problems


if __name__ == "__main__":
    load_env()
    args = sys.argv[1:]
    if "--check" in args:
        problems = preflight()
        print(f"model: {MODEL_NAME}")
        print(f"sentry_sdk: {'present' if tracing.sentry_sdk else 'MISSING'}")
        print(f"SENTRY_DSN set: {bool(os.environ.get('SENTRY_DSN'))}")
        print(f"OPENROUTER_API_KEY set: "
              f"{bool(os.environ.get('OPENROUTER_API_KEY'))}")
        for problem in problems:
            print("PROBLEM:", problem)
        print("CHECK OK" if not problems else "CHECK FAILED")
        raise SystemExit(0 if not problems else 2)
    names = [a for a in args if not a.startswith("--")] or list(CASES)
    unknown = [n for n in names if n not in CASES]
    if unknown:
        raise SystemExit(f"unknown scenario(s): {unknown}; "
                         f"choose from {list(CASES)}")
    # Refuse to spend real model calls on a run that cannot become evidence.
    if os.environ.get("OPENROUTER_API_KEY") and "--allow-no-sentry" not in args:
        problems = [p for p in preflight() if "OPENROUTER" not in p]
        if problems:
            raise SystemExit("refusing real run: " + "; ".join(problems))
    for name in names:
        case = CASES[name]
        # One conversation per scenario (bonus: Conversations), but a
        # separate trace for v1 and v2 so each waterfall stands alone.
        conv = f"submission-guardian-{name}-{uuid.uuid4().hex[:8]}"
        v1 = run_v1(case, name, conv)
        write_results()  # after every run: a later failure loses nothing
        v2 = run_v2(case, name, conv)
        write_results()
        print(f"{name}: v1={v1!r}  v2={v2!r}")
    tracing.flush()
    out = write_results()
    print(f"metrics written: {out} "
          f"({'MOCK - never publish' if any(r['mock'] for r in RESULTS) else 'real model'})")
    for r in RESULTS:
        print(f"  {r['scenario']} {r['version']} trace={r['trace_id']} "
              f"tokens={r['total_tokens']} correct={r['correct']}")
