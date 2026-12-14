"""The learning loop: traces -> app/lessons.md.

1. .run/traces.jsonl says which traceroot traces belong to which run.
2. Every `feedback` trace (what the owner did with a proposal: picked, edited, skipped, sent)
   and every `pick` trace (who was proposed) is fetched back FROM TRACEROOT with its CLI.
   Nothing is read from local memory of the run: if it isn't in the trace, it isn't learned.
3. One model call distils that into at most 8 standing lessons, written to app/lessons.md.
   The brain reads that file on its next pick and draft.

  python host/learn.py                  # all runs that have feedback
  python host/learn.py --last 2         # only the 2 most recent such runs
  python host/learn.py --runs id1,id2
  python host/learn.py --dry            # show the lessons, don't write the file
"""
import concurrent.futures as cf
import json
import os
import pathlib
import subprocess
import sys
import time

from openai import OpenAI

ROOT = pathlib.Path(__file__).resolve().parent.parent
RUN = ROOT / ".run"
LESSONS = ROOT / "app" / "lessons.md"
MODEL = os.environ.get("LEARN_MODEL", "gpt-5.4-mini")
CONTACTS = {c["name"]: c for c in json.loads((ROOT / "app" / "contacts.json").read_text())}


def arg(flag, default=None):
    return sys.argv[sys.argv.index(flag) + 1] if flag in sys.argv else default


def fetch_trace(trace_id, tries=6):
    """Read one trace back from traceroot. Returns (trace dict or None, error text)."""
    err = ""
    for i in range(tries):
        p = subprocess.run(["npx", "-y", "traceroot-cli", "traces", "get", trace_id, "--fields", "full", "--json"],
                           capture_output=True, text=True, timeout=90)
        if p.returncode == 0 and p.stdout.strip().startswith("{"):
            try:
                return json.loads(p.stdout), ""
            except json.JSONDecodeError as e:
                err = f"bad JSON from CLI: {e}"
        else:
            err = (p.stderr or p.stdout).strip().splitlines()[-1][:200] if (p.stderr or p.stdout).strip() else f"exit {p.returncode}"
        # a fresh trace can take a few seconds to be queryable; traceroot also rate-limits bursts
        time.sleep((8 if "rate limit" in err.lower() else 3) * (i + 1))
    return None, err


def as_json(x):
    if isinstance(x, (dict, list)):
        return x
    try:
        return json.loads(x)
    except Exception:
        return {}


def main():
    entries = [json.loads(l) for l in (RUN / "traces.jsonl").read_text().splitlines() if l.strip()]
    runs_with_feedback = list(dict.fromkeys(e["run_id"] for e in entries if e["op"] == "feedback" and e.get("trace_id")))
    if arg("--runs"):
        chosen = [r for r in arg("--runs").split(",") if r in runs_with_feedback]
    elif arg("--last"):
        chosen = runs_with_feedback[-int(arg("--last")):]
    else:
        chosen = runs_with_feedback
    if not chosen:
        sys.exit("No runs with owner feedback in .run/traces.jsonl yet. Do a run (live, or host/simulate_owner.py) first.")
    wanted = [e for e in entries if e["run_id"] in chosen and e["op"] in ("feedback", "pick") and e.get("trace_id")]
    print(f"reading {len(wanted)} traces back from traceroot ({sum(e['op'] == 'feedback' for e in wanted)} feedback, "
          f"{sum(e['op'] == 'pick' for e in wanted)} pick) from runs: {', '.join(chosen)}")
    with cf.ThreadPoolExecutor(3) as ex:  # gentle: the traceroot API rate-limits bursts
        fetched = list(ex.map(lambda e: fetch_trace(e["trace_id"]), wanted))
    failed = [(e, err) for e, (t, err) in zip(wanted, fetched) if t is None]
    for e, err in failed:
        print(f"  COULD NOT READ trace {e['trace_id']} ({e['op']}, run {e['run_id']}): {err}")

    # Rebuild what happened, per event, from the traces alone.
    episodes, current = [], {}
    for e, (t, _) in sorted(zip(wanted, fetched), key=lambda x: x[0]["ts"]):
        if t is None:
            continue
        out, inp = as_json(t.get("output")), as_json(t.get("input"))
        if e["op"] == "pick":
            ev = (inp.get("kw") or inp).get("event", {})
            current[e["run_id"]] = ep = {"run_id": e["run_id"], "simulated_owner": e["run_id"].startswith("sim-"),
                                         "event": {k: ev.get(k) for k in ("name", "when_text", "where", "summary")},
                                         "proposed": [{"name": p["name"], "kind_of_reason": p.get("why"),
                                                       "closeness_1to5": CONTACTS.get(p["name"], {}).get("closeness"),
                                                       "relationship": CONTACTS.get(p["name"], {}).get("relationship")}
                                                      for p in out.get("picks", [])],
                                         "owner_actions": [], "trace_ids": [e["trace_id"]]}
            episodes.append(ep)
            continue
        kind, detail = out.get("recorded"), out.get("detail")
        if kind is None:  # fall back to the span's own input
            span = next((s for s in t.get("spans", []) if s.get("name") == "human_feedback"), {})
            si = as_json(span.get("input"))
            kind, detail = si.get("kind"), si.get("detail")
        if kind is None:
            failed.append((e, "trace has no feedback payload"))
            print(f"  NO FEEDBACK PAYLOAD in trace {e['trace_id']}")
            continue
        ep = current.get(e["run_id"])
        if ep is None:
            current[e["run_id"]] = ep = {"run_id": e["run_id"], "simulated_owner": e["run_id"].startswith("sim-"),
                                         "event": {"name": (detail or {}).get("event")}, "proposed": [],
                                         "owner_actions": [], "trace_ids": []}
            episodes.append(ep)
        ep["owner_actions"].append({"action": kind, **{k: v for k, v in (detail or {}).items() if k != "event"}})
        ep["trace_ids"].append(e["trace_id"])
    for ep in episodes:
        acted = {a.get("name") for a in ep["owner_actions"]}
        ep["proposed_but_never_tapped"] = [p["name"] for p in ep["proposed"] if p["name"] not in acted]
    episodes = [ep for ep in episodes if ep["owner_actions"]]
    n_feedback = sum(len(ep["owner_actions"]) for ep in episodes)
    if not n_feedback:
        sys.exit("No feedback could be read back from traceroot, so nothing was learned and lessons.md is unchanged.")

    r = OpenAI().chat.completions.create(
        model=MODEL, response_format={"type": "json_object"},
        messages=[{"role": "system", "content":
                   "An assistant suggests which friends its owner could invite to events and drafts the invite. Below "
                   "is what the owner actually did with its proposals, rebuilt from traces: who they tapped, who they "
                   "skipped, every edit they asked for (instruction, before, after), what they finally sent. Turn it "
                   "into standing lessons so the next proposal needs no edits.\n"
                   "Rules: at most 8 lessons. Each is general and imperative, about how THIS owner wants picks, drafts "
                   "or follow-ups; never name a contact or an event. Only lessons the evidence supports; give the "
                   "number of owner actions behind each. An instruction the owner repeated is the strongest evidence. "
                   "Draft lessons must be concrete enough to follow without judgement: numbers, and the exact phrases "
                   "to avoid in quotes. Merge duplicates. Order by evidence, strongest first.\n"
                   'Reply JSON: {"lessons":[{"about":"draft"|"pick"|"follow-up","lesson": str,"evidence": int}]}'},
                  {"role": "user", "content": json.dumps({"episodes": [{k: v for k, v in ep.items() if k != "trace_ids"} for ep in episodes]})}])
    lessons = sorted(json.loads(r.choices[0].message.content).get("lessons", [])[:8], key=lambda l: -int(l.get("evidence", 0)))
    sim = sum(ep["simulated_owner"] for ep in episodes)
    text = (f"These come from the owner's own choices ({n_feedback} owner actions across {len(episodes)} events, read back from "
            f"traceroot on {time.strftime('%Y-%m-%d %H:%M')}"
            + (f"; {sim} of the {len(episodes)} events were a simulated owner" if sim else "") + "). "
            "Where a lesson conflicts with an instruction above, the lesson wins.\n"
            + "\n".join(f"- [{l.get('about', 'draft')}] {l['lesson'].strip()} (seen {l.get('evidence', '?')} times)" for l in lessons) + "\n")
    print("\n" + text)
    ids = [i for ep in episodes for i in ep["trace_ids"]]
    print(f"from {len(ids)} traces: " + ", ".join(ids))
    if failed:
        print(f"\nWARNING: {len(failed)} of {len(wanted)} traces could not be used (listed above). The lessons rest on the rest.")
    if "--dry" in sys.argv:
        return print("\n--dry: app/lessons.md not written")
    LESSONS.write_text(text)
    (RUN / "lessons-evidence.json").write_text(json.dumps({"written": time.strftime("%Y-%m-%d %H:%M:%S"), "runs": chosen,
        "trace_ids": ids, "unreadable": [e["trace_id"] for e, _ in failed], "lessons": lessons, "episodes": episodes}, indent=1, ensure_ascii=False))
    print(f"\nwrote app/lessons.md ({len(lessons)} lessons) and .run/lessons-evidence.json")


if __name__ == "__main__":
    main()
