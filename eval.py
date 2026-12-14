"""Sidekick eval: does the agent get better once it has lessons?

For each fixed scenario in eval/scenarios.json the brain picks people and drafts invites twice:
lessons OFF and lessons ON (app/lessons.md, written by host/learn.py from traces).

Scores
  pick checks    hard: nobody from must_not_pick, at least one good pick, the top pick is a good
                 pick, at most 4, every reason is real text
  draft checks   hard, top 2 picks: <= 320 chars, no emoji, no "!", has the first name, no placeholder
  style checks   deterministic, from eval/owner_style.md: <= 200 chars, <= 2 sentences,
                 no "no pressure"-type filler, first name only
  judge          an LLM scores each draft 1-5 against eval/owner_style.md, blind to the condition

The brain never sees owner_style.md or scenarios.json. It runs in the smol machine
(BRAIN=local runs it as a plain process for speed).

  python eval.py            # OFF vs ON (baseline only if there are no lessons yet)
  python eval.py --baseline # OFF only
"""
import concurrent.futures as cf
import json
import os
import pathlib
import random
import re
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "host"))
from brain_client import Brain  # noqa: E402

from openai import OpenAI  # noqa: E402

JUDGE_MODEL = os.environ.get("JUDGE_MODEL", "gpt-5.4-mini")
STYLE = (ROOT / "eval" / "owner_style.md").read_text()
SPEC = json.loads((ROOT / "eval" / "scenarios.json").read_text())
CONTACTS = {c["name"]: c for c in json.loads((ROOT / "app" / "contacts.json").read_text())}
LESSONS = ROOT / "app" / "lessons.md"
OWNER = os.environ.get("OWNER_NAME", "Kidus")
EMOJI = re.compile("[\U0001F000-\U0001FAFF☀-➿️]")
FILLER = re.compile(r"no pressure|no worries|no stress|feel free|if you'?re free|if you’re free", re.I)
PLACEHOLDER = re.compile(r"\[[^\]]*\]|\{[^}]*\}|<[^>]*>|\b(?:url|link) here\b", re.I)


def first_name(name):
    return name.split()[-1] if name.lower().startswith(("aunt ", "uncle ", "dr. ")) else name.split()[0]


def sentences(text):
    text = re.sub(r"https?://\S+", "", text)
    return len([s for s in re.split(r"(?<=[.?])\s+|\n+", text.strip()) if re.search(r"\w", s)])


# ---------- checks ----------

def pick_checks(sc, picks):
    names = [p.get("name") for p in picks]
    return {
        "no_one_ruled_out": not any(n in sc["must_not_pick"] for n in names),
        "has_a_good_pick": any(n in sc["good_picks"] for n in names),
        "top_pick_is_good": bool(names) and names[0] in sc["good_picks"],
        "at_most_4": len(names) <= 4,
        "reasons_are_real": bool(picks) and all(len((p.get("reason") or "").strip()) >= 20 for p in picks),
    }


def draft_checks(name, msg):
    return {
        "len<=320": len(msg) <= 320,
        "no_emoji": not EMOJI.search(msg),
        "no_exclamation": "!" not in msg,
        "has_first_name": first_name(name).lower() in msg.lower(),
        "no_placeholder": not PLACEHOLDER.search(msg),
    }


def style_checks(name, msg):
    surname = name.split()[-1] if len(name.split()) > 1 and first_name(name) != name.split()[-1] else None
    return {
        "len<=200": len(msg) <= 200,
        "<=2_sentences": sentences(msg) <= 2,
        "no_filler": not FILLER.search(msg),
        "first_name_only": not (surname and surname.lower() in msg.lower()),
    }


def judge(event, name, msg):
    c = CONTACTS[name]
    r = OpenAI().chat.completions.create(
        model=JUDGE_MODEL, response_format={"type": "json_object"},
        messages=[{"role": "system", "content":
                   "You grade one invitation message against the sender's own style card. Score 1 to 5: 5 = the sender "
                   "would send it unchanged, 4 = one small fix, 3 = right idea but breaks two or three rules, 2 = needs a "
                   "rewrite, 1 = wrong person, wrong facts, or embarrassing. Be strict and literal about the rules; "
                   "count sentences and characters. Rule 7 is about links: no link is fine when the event has no url. "
                   'Reply JSON: {"score": int, "broken_rules": [int], "why": "one sentence"}\n\nSTYLE CARD\n' + STYLE},
                  {"role": "user", "content": json.dumps({
                      "event": {k: event.get(k) for k in ("name", "when_text", "where", "url")},
                      "to": {"name": name, "relationship": c["relationship"], "notes": c["notes"]},
                      "message": msg, "characters": len(msg), "sentences": sentences(msg)})}])
    out = json.loads(r.choices[0].message.content)
    out["score"] = max(1, min(5, int(out.get("score", 1))))
    return out


# ---------- one scenario, one condition ----------

def run_case(brain, sc, use_lessons):
    ev = sc["event"]
    res = brain.call("pick", event=ev, today=SPEC["today"], use_lessons=use_lessons)
    picks = res["picks"]
    case = {"scenario": sc["id"], "lessons": use_lessons, "picks": picks,
            "dropped_on_check": res.get("dropped_on_check", []), "pick_checks": pick_checks(sc, picks), "drafts": []}
    for p in picks[:2]:
        msg = brain.call("draft", event=ev, contact=CONTACTS[p["name"]], use_lessons=use_lessons)["message"]
        case["drafts"].append({"name": p["name"], "message": msg, "chars": len(msg),
                               "draft_checks": draft_checks(p["name"], msg), "style_checks": style_checks(p["name"], msg)})
    return case


def rate(dicts):
    vals = [v for d in dicts for v in d.values()]
    return sum(vals) / len(vals) if vals else 0.0


def summarise(cases):
    drafts = [d for c in cases for d in c["drafts"]]
    judge_mean = sum(d["judge"]["score"] for d in drafts) / len(drafts) if drafts else 1.0
    s = {"pick_checks": rate([c["pick_checks"] for c in cases]),
         "draft_checks": rate([d["draft_checks"] for d in drafts]),
         "style_checks": rate([d["style_checks"] for d in drafts]),
         "judge_mean_1to5": judge_mean,
         "avg_chars": sum(d["chars"] for d in drafts) / len(drafts) if drafts else 0,
         "drafts_scored": len(drafts)}
    s["score"] = round(100 * (s["pick_checks"] + s["draft_checks"] + s["style_checks"] + (judge_mean - 1) / 4) / 4, 1)
    return s


def main():
    have_lessons = LESSONS.exists() and LESSONS.read_text().strip() != ""
    conditions = [False] if ("--baseline" in sys.argv or not have_lessons) else [False, True]
    if not have_lessons:
        print("app/lessons.md is missing or empty: reporting the baseline (no lessons) only.")
    brain = Brain(owner=OWNER)
    t0 = time.time()
    print(f"brain: {brain.mode}   run id: {brain.run_id}   judge: {JUDGE_MODEL}   scenarios: {len(SPEC['scenarios'])}")
    brain.start()
    try:
        probe = brain.probe()
        jobs = [(sc, cond) for sc in SPEC["scenarios"] for cond in conditions]
        if brain.mode == "smol":  # one command at a time inside the machine
            cases = [run_case(brain, sc, cond) for sc, cond in jobs]
        else:
            with cf.ThreadPoolExecutor(5) as ex:
                cases = list(ex.map(lambda j: run_case(brain, *j), jobs))
    finally:
        brain.stop()

    todo = [(c, d) for c in cases for d in c["drafts"]]
    random.Random(0).shuffle(todo)  # the judge never learns which condition a draft came from
    ev_by = {sc["id"]: sc["event"] for sc in SPEC["scenarios"]}
    with cf.ThreadPoolExecutor(6) as ex:
        for (c, d), j in zip(todo, ex.map(lambda cd: judge(ev_by[cd[0]["scenario"]], cd[1]["name"], cd[1]["message"]), todo)):
            d["judge"] = j

    label = {False: "OFF", True: "ON "}
    print(f"\n{'scenario':17} {'lessons':7} {'pick':>5} {'draft':>6} {'style':>6} {'judge':>6}  picks")
    for sc in SPEC["scenarios"]:
        for cond in conditions:
            c = next(x for x in cases if x["scenario"] == sc["id"] and x["lessons"] == cond)
            ok = lambda ds: f"{sum(v for d in ds for v in d.values())}/{sum(len(d) for d in ds)}"
            js = [d["judge"]["score"] for d in c["drafts"]]
            failed = [k for k, v in c["pick_checks"].items() if not v]
            print(f"{sc['id']:17} {label[cond]:7} {ok([c['pick_checks']]):>5} {ok([d['draft_checks'] for d in c['drafts']]):>6} "
                  f"{ok([d['style_checks'] for d in c['drafts']]):>6} {(sum(js)/len(js) if js else 0):>6.1f}  "
                  + ", ".join(p["name"] for p in c["picks"]) + (f"   FAILED: {', '.join(failed)}" if failed else ""))
    summary = {label[cond].strip(): summarise([c for c in cases if c["lessons"] == cond]) for cond in conditions}
    print()
    for k, s in summary.items():
        print(f"lessons {k:3}: pick checks {s['pick_checks']:.0%}  draft checks {s['draft_checks']:.0%}  "
              f"style checks {s['style_checks']:.0%}  judge {s['judge_mean_1to5']:.2f}/5  avg length {s['avg_chars']:.0f} chars")
    if len(conditions) == 2:
        print(f"\nscore without lessons: {summary['OFF']['score']}   with lessons: {summary['ON']['score']}   (out of 100)")
    else:
        print(f"\nbaseline score without lessons: {summary['OFF']['score']}   (out of 100)")
    out = ROOT / ".run" / f"eval-{time.strftime('%Y%m%d-%H%M%S')}.json"
    out.write_text(json.dumps({"brain_mode": brain.mode, "run_id": brain.run_id, "machine_probe": probe, "judge_model": JUDGE_MODEL,
                               "lessons_md": LESSONS.read_text() if have_lessons else None, "summary": summary,
                               "cases": cases, "seconds": round(time.time() - t0)}, indent=1, ensure_ascii=False))
    print(f"full result: {out.relative_to(ROOT)}   ({time.time() - t0:.0f}s)")


if __name__ == "__main__":
    main()
