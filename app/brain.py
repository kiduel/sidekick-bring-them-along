"""Sidekick brain. Runs INSIDE the smol machine.

It can reach only OpenAI, Notte and traceroot. It holds no Telegram or Gmail access:
it proposes (who to invite, what to say), the host shows that to the human, and only
what the human approves is ever sent.

Usage:  echo '{"op": "pick", ...}' | python brain.py      -> one JSON object on stdout
"""
import json
import os
import pathlib
import random
import re
import sys

import traceroot
from openai import OpenAI
from traceroot import Integration, observe

HERE = pathlib.Path(__file__).parent
MODEL = os.environ.get("MODEL", "gpt-5.4-mini")
PICK_MODEL = os.environ.get("PICK_MODEL", MODEL)  # ranking 50 people is the hard step
OWNER = os.environ.get("OWNER_NAME", "the user")


def lessons(use=True):
    p = HERE / "lessons.md"
    return p.read_text() if use and p.exists() and p.read_text().strip() else "(none yet)"


def owner_profile():
    p = HERE / "owner.md"
    return p.read_text() if p.exists() else "(nothing recorded)"


def contacts():
    return json.loads((HERE / "contacts.json").read_text())


def llm_json(system, user, model=None):
    r = OpenAI().chat.completions.create(
        model=model or MODEL, response_format={"type": "json_object"},
        messages=[{"role": "system", "content": system}, {"role": "user", "content": user}])
    return json.loads(r.choices[0].message.content)


# ---------- 1. understand the signup ----------

@observe(name="read_event_page", type="tool")
def read_event_page(url):
    """Open the event page in a Notte cloud browser and return its text."""
    from notte_sdk import NotteClient
    with NotteClient().Session() as s:
        s.execute(type="goto", url=url)
        md = s.scrape()
        md = md if isinstance(md, str) else getattr(md, "markdown", str(md))
        return {"session_id": s.session_id, "text": md[:9000]}


@observe(name="understand_signup", type="agent")
def understand_signup(email=None, url=None, today=None, asked=False, **_):
    """From a confirmation email (and/or an event link) work out what the event is."""
    text = (email or {}).get("text", "")
    if not url:
        m = re.search(r"https://(?:lu\.ma|luma\.com|www\.eventbrite\.com/e|partiful\.com/e)/[^\s)>\"']+", text)
        url = m.group(0) if m else None
    page = {"text": "", "session_id": None}
    if url:
        try:
            page = read_event_page(url)
        except Exception as e:  # the page is a bonus; the email alone can be enough
            page = {"text": "", "session_id": None, "error": str(e)[:200]}
    out = llm_json(
        "You read an event confirmation email and the event's web page. Decide if this is a confirmation that "
        f"{OWNER} signed up for / registered for a real-world event ("
        + (f"{OWNER} asked you to look in their inbox, so a reminder about an event they are registered for counts too"
           if asked else "a reminder about an event they joined earlier is not a new signup")
        + "; an event link sent with no email counts as a signup). Extract the facts. Use ISO 8601 with UTC "
        "offset for times; if the end time is unknown assume 2 hours. Today is " + str(today) + ". "
        'Reply JSON: {"is_event_signup": bool, "name": str, "when_text": str, "start_iso": str, "end_iso": str, '
        '"where": str, "summary": "one sentence on what it is and who it is for", '
        '"details": "practical facts stated on the page a guest might ask about (cost, what to bring, food, schedule, '
        'parking, dress, who it is for), as short plain sentences; empty string if none"}',
        json.dumps({"email": email, "event_page_text": page["text"]}))
    if (not email or asked) and out.get("name"):  # the owner handed us this event themselves: it counts
        out["is_event_signup"] = True
    # Links in emails carry the owner's personal guest key (?pk=...). The page is read with it,
    # but only the bare event address is kept, since this is the link that goes into invites.
    out["url"] = url.split("?")[0].split("#")[0] if url else None
    out["notte_session"] = page.get("session_id")
    if page.get("error"):
        out["page_error"] = page["error"]
    return out


# ---------- 2. pick people, with reasons ----------

@observe(name="pick_people", type="tool")
def pick(event, use_lessons=True, contact_list=None, today=None, home_city="San Francisco", **_):
    people = list(contact_list or contacts())
    random.Random(event.get("name", "")).shuffle(people)  # list order must not decide who gets picked
    out = llm_json(
        f"You help {OWNER} bring a friend to something they already signed up for. {OWNER} lives in {home_city}. "
        f"Today is {today}.\n"
        "Step 1, shortlist: go through ALL contacts and list the 6 to 10 whose interests, work or notes connect to "
        "THIS event's subject (a jazz fan for a concert, a builder for a hackathon). For each give: what connects "
        "them to this event, whether they can be there (city, the event's weekday and time against their stated "
        "schedule, travel, conflicts), and whether an invite is welcome (relationship state).\n"
        "The link must be to what THIS event actually is. A note about hackathons or AI does not connect someone to a "
        "holiday market, a concert or a hike; for those, look for the people whose notes are about that kind of "
        "thing (crafts, food, music, outdoors, their kids, a gift they are hunting for) or about wanting to see "
        f"{OWNER}. Different kinds of event should surface different people.\n"
        "Step 2, rank: from the shortlist choose at most 4, best first. Drop anyone who cannot attend, whose notes "
        "say to keep distance, or whose only link to the event is that they are free. Each reason must cite "
        "specific notes about that person and be true to them. Do not pad: two strong picks beat four weak ones, "
        "and zero is a fine answer. Prefer picks that are good for different reasons. If a pick has a real caveat, "
        f"say it. The reason is shown to {OWNER} and must prove you remember this person and know {OWNER}: two or "
        "three short sentences addressed to {OWNER} as 'you'. First, why THEY would want this, quoting the specific "
        "details recorded about them (what they said, what they are working on or going through, a quirk). Then why "
        f"YOU would enjoy bringing them, using what is recorded about {OWNER} and about your history together (when "
        "you last saw them, something you said you would do together, what you would talk about there). The reader "
        f"is {OWNER}, so the friend is always third person by first name (\"Felix plays bass and keeps asking people "
        f"to his shows. You like small-room music and haven't seen him since October.\"). Never address the friend, "
        "never write 'I', never write the owner's name. Only "
        "recorded facts; never invent a memory. Start with the reason itself, not with 'You should'.\n"
        "Tone of each reason: a good friend nudging, warm and a little playful, who cares about these friendships "
        "(\"You two keep saying you'll do a hackathon together. This is the one.\"). Show what bringing them could do "
        "for the friendship (catching up after months, backing them at a moment that matters to them). No emoji.\n"
        f"Also write 'opener': one or two sentences to {OWNER} from that same friend's voice, glad they are going, "
        "naming the event casually, and framing this as a chance to bring someone along and get closer to them. "
        "Playful, not salesy, at most one emoji.\n"
        "Step 3, left out: name up to 3 people someone might expect on the list (close friends, obvious fits) that "
        "you left out, each with the recorded fact that rules them out (away, a clash that day, asked for space).\n"
        'Reply JSON: {"shortlist":[{"name": str, "link_to_event": str, "can_attend": str, "welcome": str}], '
        '"picks":[{"name": str, "why": "2-4 word label of the kind of reason", "reason": str}], '
        '"left_out":[{"name": str, "reason": "under 12 words"}], "opener": str}.'
        f"\n\nWhat is recorded about {OWNER}:\n" + owner_profile()
        + "\n\nLessons learned from past runs:\n" + lessons(use_lessons),
        json.dumps({"event": event, "contacts": people}), model=PICK_MODEL)
    by = {c["name"]: c for c in people}
    picks = [p for p in out["picks"] if p.get("name") in by][:4]
    dropped = []
    if picks:  # second look, one person at a time, with only their own record in view
        check = llm_json(
            f"Strict check before {OWNER} is shown these invite suggestions. Today is {today}. For each person decide "
            "keep or drop. DROP if their notes show they cannot be at this event at its day and time (other city, "
            "travelling then, a standing commitment at that weekday and time, not going out), if the notes say to keep "
            "distance, or if their only link to the event is being free or being good company. KEEP if a note "
            "or interest ties them to this event or its general area (a music person for a concert, a builder or "
            "someone trying to get into tech for a hackathon) and nothing blocks them. When unsure whether a "
            "schedule note really collides with the event's day and time, keep them. Someone who lives in another city and is not recorded as visiting on the event date cannot attend: drop. Compare clock times literally: a "
            "morning habit (sleeps until noon) does not block an evening event; being tired on Sundays is not a "
            "block. Loving the kind of thing the event is (music for a concert, art or crafts or food for a makers "
            "market) IS a real tie, not 'only good company'. "
            'Reply JSON: {"verdicts":[{"name": str, "keep": bool, "why": "the blocking fact, under 12 words"}]}',
            json.dumps({"event": event, "suggestions": [{"suggested_reason": p["reason"], "person": by[p["name"]]} for p in picks]}))
        keep = {v["name"] for v in check.get("verdicts", []) if v.get("keep")}
        dropped = [v for v in check.get("verdicts", []) if not v.get("keep")]
        picks = [p for p in picks if p["name"] in keep]
    shown = {p["name"] for p in picks}
    left = [{"name": v["name"], "reason": v.get("why", "")} for v in dropped]
    left += [x for x in out.get("left_out") or [] if isinstance(x, dict) and x.get("name") in by
             and x["name"] not in shown and x["name"] not in {l["name"] for l in left}]
    return {"picks": picks, "dropped_on_check": dropped, "left_out": left[:3], "opener": out.get("opener") or "", "shortlist": out.get("shortlist", [])}


# ---------- 3. draft the invite ----------

@observe(name="draft_invite", type="tool")
def draft(event, contact, instruction=None, previous=None, use_lessons=True, offer=None, **_):
    msg = llm_json(
        (f"Getting-there plan for this person, decided with the whole group in view: \"{offer}\". Use exactly this as "
         "the one concrete offer in the message, in your own casual words, and make no other logistics offer (this "
         "overrides any lesson that names a specific offer). " if offer else "") +
        f"Write a chat message from {OWNER} inviting this person to the event. It must sound like {OWNER} texting a "
        "friend: short (under 320 characters), warm, one concrete reason tied to what you know about them, the day and "
        "place, the event link if the event has a url (paste the real url, never a placeholder; leave it out if there is "
        "none), and easy to say no to. No emoji, no exclamation marks, no sales tone, never mention an "
        "assistant or AI. Fit the relationship (close friend vs acquaintance). "
        + ("Revise the previous draft following the instruction exactly; the instruction overrides every default above, "
           "and anything the instruction removed must stay removed. " if instruction else "")
        + 'Reply JSON: {"message": str}.\n\nLessons learned from past runs:\n' + lessons(use_lessons),
        json.dumps({"event": event, "contact": contact, "previous_draft": previous, "instruction": instruction}))["message"]
    url = (event or {}).get("url") or ""
    wants_no_link = bool(instruction and re.search(r"\b(no|without|remove|drop|skip)\b[^.]*\blink", instruction, re.I))
    if url and url not in msg and not wants_no_link:  # the friend needs the link to sign up: never leave it to chance
        msg = msg.rstrip() + " " + url
    return {"message": msg}


# ---------- 4. read the friend's reply ----------

@observe(name="read_reply", type="tool")
def read_reply(event, contact, invite, reply, **_):
    return llm_json(
        "A friend replied to an invitation. Classify it. 'joined' only if they clearly say they signed up / "
        "registered / are coming. 'declined' if they say no. 'question' if they ask something. Otherwise 'unclear'. "
        'Reply JSON: {"status": "joined"|"declined"|"question"|"unclear", "summary": "one short sentence for the user"}',
        json.dumps({"event": event, "friend": contact.get("name"), "invite": invite, "reply": reply}))


# ---------- 5. one small hangout suggestion ----------

@observe(name="suggest_hangout", type="tool")
def hangout(event, contact, use_lessons=True, **_):
    return llm_json(
        f"The friend just said they are coming. Write ONE short follow-up chat message from {OWNER} suggesting one "
        "small, concrete thing to do together around the event (e.g. coffee nearby 30 minutes before, walk over "
        "together). Under 200 characters, no emoji, no exclamation marks, casual. Never name a specific cafe, bar or "
        "venue unless it appears in the event details. "
        'Reply JSON: {"message": str}.\n\nLessons learned from past runs:\n' + lessons(use_lessons),
        json.dumps({"event": event, "contact": contact}))


# ---------- learning signal ----------

@observe(name="human_feedback", type="tool")
def feedback(kind, detail, **_):
    """Record what the human did with a proposal (picked, skipped, edited). The learning loop reads these."""
    return {"recorded": kind, "detail": detail}


@observe(name="learn_from_edit", type="tool")
def learn_from_edit(instruction, before, after, **_):
    """Turn one piece of the owner's feedback on drafts into a lasting lesson, if it is one."""
    return llm_json(
        f"{OWNER} just gave feedback on invite drafts. Decide whether it shows a lasting preference about how "
        f"{OWNER} writes invites (length, tone, what to offer, what to leave out) rather than a one-off fact about "
        "this event or person. If lasting and not already covered by the existing lessons, write it as one short "
        "imperative rule for future drafts. Otherwise lesson is null. "
        'Reply JSON: {"lesson": str|null, "said_to_owner": "the preference in under 14 words, starting with a verb like prefer/keep/skip"}',
        json.dumps({"feedback": instruction, "drafts_before": before, "drafts_after": after, "existing_lessons": lessons()}))


# ---------- several friends at once ----------

@observe(name="draft_all", type="tool")
def draft_all(event, people, instruction=None, previous=None, use_lessons=True, **_):
    """One invite per chosen person. `instruction` is the owner's general feedback on the whole batch."""
    previous = previous or {}
    from concurrent.futures import ThreadPoolExecutor
    offers = {}
    try:  # think about the group before writing to anyone: who is near, who is on the way, who should just meet there
        offers = llm_json(
            f"{OWNER} is inviting these people to the same event, each in a separate private message. Decide the one "
            f"getting-there offer {OWNER} makes to each, so the offers make sense together. Use where the event is, "
            f"where {OWNER} lives and how they get around, and where each person lives. Rules: {OWNER} can only be in "
            "one place, so at most ONE person gets 'I'll meet you at the door/entrance'. If {OWNER} has a car, the closest friend in the same "
            f"city should get a pickup ('I'll swing by and get you on my way'); another person in the same city can "
            "travel over together or meet at the entrance. Someone coming from another city or far side: suggest meeting there at a set time, or "
            "meeting at the nearest transit stop. If two invitees live near each other, you may suggest they come "
            "together. Different people should get different offers where the facts allow. Never invent an address "
            "or neighbourhood that is not given. "
            'Reply JSON: {"offers": {"<name>": "one short phrase, e.g. pick you up on my way over"}}',
            json.dumps({"event": event, "owner": owner_profile(), "owner_feedback": instruction,
                        "people": [{k: c.get(k) for k in ("name", "city", "relationship", "notes")} for c in people]}))["offers"]
    except Exception:
        pass

    def one(c):
        note = None
        if instruction:
            note = (instruction + "  (This feedback was given on a batch of invites to: "
                    + ", ".join(p["name"] for p in people) + ". Apply what applies to this person; if it names "
                    "someone else only, keep this draft as it is.)")
        return c["name"], draft(event, c, instruction=note, previous=previous.get(c["name"]), use_lessons=use_lessons,
                                offer=offers.get(c["name"]))["message"]

    with ThreadPoolExecutor(4) as ex:
        return {"drafts": dict(ex.map(one, people)), "offers": offers}


@observe(name="owner_says", type="tool")
def owner_says(stage, text, names, **_):
    """Understand a free-text or spoken message from the owner at a given point in the flow."""
    return llm_json(
        f"{OWNER} is talking to their assistant about inviting friends to an event. Stage: '{stage}'. "
        "At stage 'picking' they choose who to invite from the suggested names. At stage 'drafts' they are looking at "
        "the invite drafts and either approve sending, give feedback to change the drafts, or drop someone. "
        "Classify the message. action: 'choose' (they name who to invite; put exact suggested names in names; 'all' "
        "or 'everyone' means every name), 'go' (send / go ahead / looks good), 'feedback' (they want the drafts "
        "changed; put their request in instruction, in their words), 'drop' (remove people; names), 'cancel' (invite "
        "nobody), or 'other'. Only use names from the suggested list. "
        'Reply JSON: {"action": str, "names": [str], "instruction": str}',
        json.dumps({"suggested_names": names, "message": text}))


@observe(name="friend_turn", type="tool")
def friend_turn(event, contact, state, thread, reply, coming=None, open_idea=None, **_):
    """A friend wrote back. Decide what it means and, only when it is routine, reply as the owner."""
    return llm_json(
        f"You are coordinating a group outing for {OWNER}: {OWNER} approved the invitations and asked you to handle "
        f"the routine back-and-forth with each friend in {OWNER}'s private chat with them, as {OWNER}. "
        "You may reply on your own ONLY when it is routine: (1) a question the event facts answer (time, place, "
        "cost, what it is, link, what to bring if stated); (2) a short friendly acknowledgement of a yes, a no, or "
        "an answer about a plan that is already agreed. Write one or two short casual sentences, first person as "
        f"{OWNER}, no emoji, no exclamation marks, never mention an assistant. Never invent a fact and never commit "
        f"{OWNER} to anything new. "
        f"If the friend proposes or asks for something NEW (coffee or food before, meeting earlier, going together, "
        "a ride, bringing someone else, changing a plan, staying over, money) put a short neutral description in "
        f"'idea' and do not accept or refuse it: {OWNER} decides. If they ask something only {OWNER} can answer, "
        "set needs_owner true. In both cases reply_to_friend must be null unless the same message also contains a "
        "routine question you can answer. "
        "kind: 'joined' (they clearly say they are coming or signed up), 'declined', 'question', 'idea', "
        "'idea_yes' / 'idea_no' (open_idea is set, this friend was asked about it, and they agree / pass), 'other'. "
        "Any plan the friend mentions (coffee, food, drinks, meeting earlier, a ride, going together) that is not the "
        "open idea they were asked about and was not already agreed earlier in this conversation IS a new idea, "
        "even when phrased as if it were settled ('coffee sounds good'): do not agree to it. "
        "Use 'idea' only for something the whole group could join (coffee, food, meeting earlier, going together). A "
        f"personal request to {OWNER} (money, a ride, a place to stay, a favour) is not an idea: set needs_owner true. "
        "Separately set coming: true whenever this message shows they intend to come (a yes, 'I'm down', or "
        "proposing plans for the day such as coffee before), even if kind is 'idea' or 'question'. "
        'Reply JSON: {"kind": str, "coming": bool, "idea": str|null, "reply_to_friend": str|null, "needs_owner": bool, '
        '"summary": "one short sentence telling the owner what the friend said"}',
        json.dumps({"event": event, "friend": contact, "state_with_this_friend": state, "others_coming": coming or [],
                    "open_idea_this_friend_was_asked_about": open_idea, "conversation_so_far": thread,
                    "friend_just_wrote": reply}))


@observe(name="compose", type="tool")
def compose(event, contact, purpose, coming=None, thread=None, use_lessons=True, **_):
    """Write one short chat message as the owner, for a purpose the host decided."""
    return llm_json(
        f"Write ONE short chat message from {OWNER} to this friend. Purpose: {purpose} "
        "Casual, first person, under 280 characters, no emoji, no exclamation marks, never mention an assistant. "
        "Use only facts given to you; never name a cafe, bar or venue that is not in the event facts or the purpose. "
        'Reply JSON: {"message": str}.\n\nLessons learned from past runs:\n' + lessons(use_lessons),
        json.dumps({"event": event, "friend": contact, "others_coming": coming or [], "conversation_so_far": thread or []}))


OPS = {"understand_signup": understand_signup, "pick": pick, "draft": draft,
       "read_reply": read_reply, "hangout": hangout, "feedback": feedback,
       "draft_all": draft_all, "owner_says": owner_says, "friend_turn": friend_turn, "compose": compose,
       "learn_from_edit": learn_from_edit}

if __name__ == "__main__":
    req = json.loads(sys.stdin.read())
    traceroot.initialize(integrations=[Integration.OPENAI])
    op = req.pop("op")

    @observe(name=f"sidekick.{op}", type="agent")
    def call(run_id=None, **kw):
        out = OPS[op](**kw)
        out["trace_id"] = traceroot.get_current_trace_id()
        return out

    try:
        result = call(**req)
    except Exception as e:
        result = {"error": f"{type(e).__name__}: {e}"[:400]}
    traceroot.flush()
    print("\n@@RESULT@@" + json.dumps(result))
