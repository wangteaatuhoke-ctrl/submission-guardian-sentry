"""Turn runs.json into the post's results table, or refuse.

One source of numbers: the article and the video read the table this script
prints, never hand-copied figures. It refuses mock runs, incomplete sets,
duplicate or extra runs, empty conversation ids, missing numeric
fields, missing draft reminders, and duplicate trace ids, because each of those means
the run is not publishable evidence yet.

Usage: python3 report.py [runs.json] [--allow-mock]
--allow-mock exists only so the table shape can be tested offline; its
output is stamped MOCK and must never be published.
"""
import json
import os
import sys

EXPECTED = {
    ("draft_looks_done", "v1"): False,   # the bug: wrong on purpose
    ("draft_looks_done", "v2"): True,
    ("really_submitted", "v1"): True,
    ("really_submitted", "v2"): True,
    ("no_activity_draft", "v1"): True,
    ("no_activity_draft", "v2"): True,
}
LABELS = {"draft_looks_done": "Draft that looks done (2/5)",
          "really_submitted": "Really submitted (positive control)",
          "no_activity_draft": "No activity, still a draft (negative control)"}


NUMERIC = ("input_tokens", "output_tokens", "total_tokens", "cost_usd",
           "model_latency_ms", "run_latency_ms")
DRAFT_V2 = (("draft_looks_done", "v2"), ("no_activity_draft", "v2"))


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def validate(runs, allow_mock=False):
    problems = []
    if not isinstance(runs, list):
        return ["runs is not a list"]
    if len(runs) != len(EXPECTED):
        problems.append(f"expected exactly {len(EXPECTED)} runs, "
                        f"got {len(runs)}")
    seen = {}
    for run in runs:
        if not isinstance(run, dict):
            problems.append("a run is not an object")
            continue
        key = (run.get("scenario"), run.get("version"))
        if key in seen:
            problems.append(f"duplicate run {key}")
            continue
        if key not in EXPECTED:
            problems.append(f"unexpected run {key}")
            continue
        seen[key] = run
    for key, correct in EXPECTED.items():
        r = seen.get(key)
        if r is None:
            problems.append(f"missing run {key}")
            continue
        if r.get("correct") != correct:
            problems.append(f"{key} correct={r.get('correct')}, "
                            f"expected {correct}")
        if not str(r.get("conversation_id") or "").strip():
            problems.append(f"{key} has no conversation_id")
        if r.get("mock") and not allow_mock:
            problems.append(f"{key} is a mock run")
        if not allow_mock:
            for field in NUMERIC:
                if not _is_number(r.get(field)):
                    problems.append(f"{key} has no numeric {field}")
                elif r[field] < 0:
                    problems.append(f"{key} has negative {field}")
            for field in ("input_tokens", "output_tokens", "total_tokens"):
                if _is_number(r.get(field)) and r[field] <= 0:
                    problems.append(f"{key} has no {field}")
            if not r.get("trace_id"):
                problems.append(f"{key} has no trace_id")
            if not str(r.get("model_text") or "").strip():
                problems.append(f"{key} has empty model text")
    traces = [r["trace_id"] for r in seen.values() if r.get("trace_id")]
    if len(traces) != len(set(traces)):
        problems.append("trace ids are not unique (runs shared a trace)")
    conversations = []
    for scenario in LABELS:
        convs = {r.get("conversation_id") for (name, _), r in seen.items()
                 if name == scenario and r.get("conversation_id")}
        if len(convs) > 1:
            problems.append(f"{scenario} v1/v2 are not one conversation")
        conversations.extend(convs)
    if len(conversations) != len(set(conversations)):
        problems.append("scenarios share a conversation_id")
    for key in DRAFT_V2:
        run = seen.get(key)
        if run is not None and not run.get("reminder"):
            problems.append(f"{key} wrote no finalisation reminder")
    submitted = seen.get(("really_submitted", "v2"))
    if submitted is not None and submitted.get("reminder"):
        problems.append("really_submitted v2 wrote a reminder it "
                        "should not need")
    return problems

def table(runs):
    seen = {(r["scenario"], r["version"]): r for r in runs}
    lines = ["| Scenario | Version | Verdict | Correct | Tokens (in/out/total) "
             "| Model latency | Cost | Trace |",
             "|---|---|---|---|---|---|---|---|"]
    for scenario, label in LABELS.items():
        for version in ("v1", "v2"):
            r = seen[(scenario, version)]
            cost = r.get("cost_usd")
            lines.append(
                f"| {label if version == 'v1' else ''} | {version} "
                f"| {r['verdict']} | {'yes' if r['correct'] else 'NO'} "
                f"| {r.get('input_tokens')}/{r.get('output_tokens')}"
                f"/{r.get('total_tokens')} "
                f"| {(r.get('model_latency_ms') or 0) / 1000:.2f}s "
                f"| {'$0' if cost == 0 else cost} "
                f"| `{(r.get('trace_id') or 'none')[:8]}` |")
    return "\n".join(lines)


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    allow_mock = "--allow-mock" in sys.argv
    path = args[0] if args else os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "runs.json")
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    problems = validate(data["runs"], allow_mock)
    if problems:
        print("NOT PUBLISHABLE:")
        for problem in problems:
            print("-", problem)
        raise SystemExit(2)
    if allow_mock:
        print("MOCK TABLE - SHAPE TEST ONLY, NEVER PUBLISH\n")
    print(table(data["runs"]))
    print(f"\nModel: {data['runs'][0].get('model')} · "
          f"generated {data.get('generated_at')}")
