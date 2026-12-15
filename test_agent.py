import copy
import io
import json
import os
import urllib.error

import pytest

import agent
import report
import tracing


@pytest.fixture(autouse=True)
def offline(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("SENTRY_DSN", raising=False)
    monkeypatch.setenv("SUBMISSION_GUARDIAN_REMINDERS",
                       str(tmp_path / "reminders.json"))
    agent.RESULTS.clear()


def test_v1_wrong_on_draft_that_looks_done():
    assert agent.run_v1(agent.CASES["draft_looks_done"]) == "done"


def test_v2_catches_the_draft():
    assert agent.run_v2(agent.CASES["draft_looks_done"]).startswith("NOT submitted")


def test_v2_positive_control_really_submitted():
    assert agent.run_v2(agent.CASES["really_submitted"]).startswith("submitted")


def test_v2_negative_control_no_activity():
    assert agent.run_v2(agent.CASES["no_activity_draft"]).startswith("NOT submitted")


def test_draft_ignored_only_when_done_was_claimed():
    agent.run_v1(agent.CASES["draft_looks_done"], "draft_looks_done")
    agent.run_v1(agent.CASES["no_activity_draft"], "no_activity_draft")
    assert [r["draft_ignored"] for r in agent.RESULTS] == [True, False]
    assert [r["correct"] for r in agent.RESULTS] == [False, True]


def test_v2_reminder_is_persisted_and_traced():
    agent.run_v2(agent.CASES["draft_looks_done"], "draft_looks_done", "conv-1")
    saved = json.load(open(os.environ["SUBMISSION_GUARDIAN_REMINDERS"]))
    assert saved["draft_looks_done"]["steps_left"] == 3
    spans = {s["name"]: s for s in tracing.local_spans}
    reminder = spans["execute_tool schedule_finalisation_reminder"]
    assert reminder["attrs"]["app.reminder.persisted"] is True
    assert json.loads(reminder["attrs"]["gen_ai.tool.call.result"])["steps_left"] == 3
    assert agent.RESULTS[0]["conversation_id"] == "conv-1"


def test_v2_submitted_writes_no_reminder():
    agent.run_v2(agent.CASES["really_submitted"], "really_submitted")
    assert not os.path.exists(os.environ["SUBMISSION_GUARDIAN_REMINDERS"])
    assert agent.RESULTS[0]["reminder"] is None


def test_tool_span_carries_the_ignored_fields():
    agent.run_v1(agent.CASES["draft_looks_done"], "draft_looks_done")
    span = next(s for s in tracing.local_spans
                if s["name"] == "execute_tool check_submission")
    result = json.loads(span["attrs"]["gen_ai.tool.call.result"])
    assert result["status"] == "draft" and result["submitted_id"] is None
    assert span["attrs"]["draft"] is True


def _http_error(code):
    return urllib.error.HTTPError("https://example.invalid", code, "x", {},
                                  io.BytesIO(b""))


def test_transient_5xx_retried_once(monkeypatch):
    calls = []

    def fake(request, timeout):
        calls.append(1)
        if len(calls) == 1:
            raise _http_error(503)
        return io.BytesIO(json.dumps({"ok": True}).encode())

    monkeypatch.setattr(agent.urllib.request, "urlopen", fake)
    monkeypatch.setattr(agent.time, "sleep", lambda s: None)
    data, attempts = agent._post_model(object())
    assert data == {"ok": True} and attempts == 2


@pytest.mark.parametrize("code", [401, 429])
def test_4xx_and_rate_limit_never_retried(monkeypatch, code):
    calls = []

    def fake(request, timeout):
        calls.append(1)
        raise _http_error(code)

    monkeypatch.setattr(agent.urllib.request, "urlopen", fake)
    with pytest.raises(RuntimeError, match=str(code)):
        agent._post_model(object())
    assert len(calls) == 1


def test_report_refuses_mock_and_accepts_shape():
    for name, case in agent.CASES.items():
        agent.run_v1(case, name, f"conv-{name}")
        agent.run_v2(case, name, f"conv-{name}")
    assert report.validate(agent.RESULTS)  # mock: refused
    assert report.validate(agent.RESULTS, allow_mock=True) == []
    assert "Draft that looks done" in report.table(agent.RESULTS)


def test_mock_span_carries_no_token_usage():
    agent.call_model("system", "field work complete")
    span = tracing.local_spans[-1]
    assert not any("usage" in key for key in span["attrs"])


def test_mock_refused_when_dsn_configured(monkeypatch):
    monkeypatch.setenv("SENTRY_DSN", "dsn-set-not-a-real-value")
    with pytest.raises(RuntimeError, match="refusing mock"):
        agent.call_model("system", "user")


def _publishable_runs():
    """Synthetic shape for the validator only; never a published figure."""
    for name, case in agent.CASES.items():
        agent.run_v1(case, name, f"conv-{name}")
        agent.run_v2(case, name, f"conv-{name}")
    runs = copy.deepcopy(agent.RESULTS)
    for i, run in enumerate(runs):
        run.update(mock=False, input_tokens=10, output_tokens=5,
                   total_tokens=15, cost_usd=0, model_latency_ms=100,
                   run_latency_ms=120, trace_id=f"trace-{i}",
                   model_text="sentence")
    return runs


def test_report_accepts_exact_publishable_shape():
    assert report.validate(_publishable_runs()) == []


@pytest.mark.parametrize("mutate", [
    lambda r: r.append(copy.deepcopy(r[0])),          # duplicate + extra count
    lambda r: r.__setitem__(0, {**r[0], "scenario": "extra"}),
    lambda r: r[0].__setitem__("conversation_id", ""),
    lambda r: r[0].__setitem__("cost_usd", None),
    lambda r: r[0].__setitem__("model_latency_ms", None),
    lambda r: r[0].__setitem__("input_tokens", None),
    lambda r: r[1].__setitem__("reminder", None),      # draft_looks_done v2
    lambda r: r[5].__setitem__("reminder", None),      # no_activity_draft v2
    lambda r: r.pop(),
])
def test_report_refuses_broken_sets(mutate):
    runs = _publishable_runs()
    mutate(runs)
    assert report.validate(runs)
