"""Spike core: pick who to invite (with reasons) and draft per-person invites. Traced with traceroot."""
import json, os, sys, pathlib
import traceroot
from traceroot import Integration, observe
from openai import OpenAI

HERE = pathlib.Path(__file__).parent
MODEL = os.environ.get("MODEL", "gpt-5.4-mini")

def llm_json(system, user):
    r = OpenAI().chat.completions.create(model=MODEL, response_format={"type": "json_object"},
        messages=[{"role": "system", "content": system}, {"role": "user", "content": user}])
    return json.loads(r.choices[0].message.content)

@observe(name="pick_people", type="tool")
def pick(event, contacts, lessons):
    return llm_json(
        "You help Michael bring friends to things he already signed up for. Pick up to 3 contacts who would "
        "plausibly come. Each reason must cite a specific note from that contact; if there is no specific note, "
        "do not pick them. Never pick someone who cannot attend (wrong city, stated conflict). "
        'Reply JSON: {"picks":[{"name":..., "reason":...}]}. Lessons so far:\n' + lessons,
        json.dumps({"event": event, "contacts": contacts}))["picks"]

@observe(name="draft_invite", type="tool")
def draft(event, contact, lessons):
    return llm_json(
        "Write a text message from Michael inviting this person to the event. Sound like a person texting: "
        "short, warm, one concrete detail, easy to say no to, no exclamation marks or emoji. Fit the "
        'relationship. Reply JSON: {"message": ...}. Lessons so far:\n' + lessons,
        json.dumps({"event": event, "contact": contact}))["message"]

@observe(name="bring_them_along", type="agent")
def run(event):
    contacts = json.loads((HERE / "contacts.json").read_text())
    lessons = (HERE / "lessons.md").read_text() if (HERE / "lessons.md").exists() else "(none)"
    picks = pick(event, contacts, lessons)
    by = {c["name"]: c for c in contacts}
    drafts = {p["name"]: draft(event, by[p["name"]], lessons) for p in picks if p["name"] in by}
    return {"picks": picks, "drafts": drafts, "trace_id": traceroot.get_current_trace_id()}

if __name__ == "__main__":
    traceroot.initialize(integrations=[Integration.OPENAI])
    event = {"name": "Personal Agents Hackathon", "when": "Sunday Dec 13, 9:00-19:30", "where": "Frontier Tower, San Francisco",
             "url": "https://example.com/event"}
    out = run(event)
    traceroot.flush()
    print(json.dumps(out, indent=1))
