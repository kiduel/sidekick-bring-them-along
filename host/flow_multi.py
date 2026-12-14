"""Sidekick flow for several friends at once (the live bot uses this; flow.py is the one-by-one version).

What the owner decides:
  1. who to invite        tap names (several) or just say it, by text or voice
  2. the batch of drafts  one message with every draft; "go ahead", or general feedback, by text or voice
     That go-ahead also covers a stated scope: after it, the agent may answer a friend's question about the
     event from the event's own facts, and ask whoever says yes about meeting up beforehand.
Everything else a friend asks (anything needing the owner's own knowledge or opinion) is handed back.
The brain (in the smol machine) only proposes text; this file decides what is sent.
"""
import asyncio
import datetime as dt
import json
import os
import pathlib

APP = pathlib.Path(__file__).resolve().parent.parent / "app"
PRIVATE = ("email", "telegram", "phone")  # never shown to the model


def demo_overrides():
    """DEMO_FRIENDS="Tariq=@handle,mail@x.com;Lucia=@other,other@x.com" lets different teammates play different
    made-up contacts. Anyone not listed falls back to DEMO_FRIEND_TELEGRAM / DEMO_FRIEND_EMAIL."""
    out = {}
    for part in filter(None, (p.strip() for p in os.environ.get("DEMO_FRIENDS", "").split(";"))):
        who, _, rest = part.partition("=")
        bits = [b.strip() for b in rest.split(",") if b.strip()]
        out[who.strip().lower()] = {"telegram": next((b for b in bits if b.startswith("@")), ""),
                                    "email": next((b for b in bits if "@" in b and not b.startswith("@")), "")}
    return out


class MultiFlow:
    def __init__(self, brain, ui, sender, mail, owner_name):
        self.brain, self.ui, self.sender, self.mail, self.owner = brain, ui, sender, mail, owner_name
        self.contacts = {c["name"]: c for c in json.loads((APP / "contacts.json").read_text())}
        over = demo_overrides()
        for name, c in self.contacts.items():
            if (c.get("email") or "").endswith("@example.com"):  # made-up person: a teammate plays them
                o = over.get(name.split()[0].lower(), {})
                c["email"] = o.get("email") or os.environ.get("DEMO_FRIEND_EMAIL", "")
                c["telegram"] = o.get("telegram") or c.get("telegram") or os.environ.get("DEMO_FRIEND_TELEGRAM", "")
        self.reset()

    def reset(self):
        self.event, self.stage = None, "idle"   # idle -> picking -> drafts -> out
        self.picks = {}        # name -> reason the brain gave
        self.chosen = []       # names the owner ticked
        self.pick_msg = None   # message id of the pick list (its buttons get updated)
        self.drafts = {}       # name -> text
        self.people = {}       # name -> {"state": invited|joined|declined|meetup_asked|meetup_yes|meetup_no, "thread": [...]}
        self.last_out = {}     # name -> when we last wrote to them
        self.calendar_id = None
        self.idea = None       # a friend's new idea: {"text","by","status": pending|open|declined,"asked":[...],"answers":{}}
        self.pending_q = None  # friend whose question is waiting for the owner's own answer
        self.editing = None    # kept so the runner's checks work; this flow has no per-draft edit mode

    # ---- helpers ----
    def public(self, name):
        return {k: v for k, v in self.contacts[name].items() if k not in PRIVATE}

    @staticmethod
    def first(name):
        return name.split()[0]

    @property
    def via(self):
        return getattr(self.sender, "label", "your own account")

    @property
    def handoff(self):
        return hasattr(self.sender, "link")

    async def ask(self, op, **kw):
        return await asyncio.to_thread(self.brain.call, op, **kw)

    async def note(self, kind, **detail):
        try:
            await self.ask("feedback", kind=kind, detail={"event": (self.event or {}).get("name"), **detail})
        except Exception:
            pass  # the learning signal must never break the chore

    def coming(self, but=None):
        return [self.first(n) for n, p in self.people.items() if p["state"] == "joined" and n != but]

    async def send_to(self, name, text):
        await self.sender.send(self.contacts[name], text)
        self.people[name]["thread"].append({"from": self.owner, "text": text})
        self.last_out[name] = dt.datetime.now().timestamp()

    # ---- trigger ----
    async def on_signup(self, email=None, url=None, asked=False):
        await self.ui.say(f"Found this in your Gmail: \"{email['subject'][:80]}\". Reading the event page..." if asked and email
                          else "Looking at what you just signed up for...")
        ev = await self.ask("understand_signup", email=email, url=url, asked=asked, today=dt.date.today().isoformat())
        if not ev.get("is_event_signup"):
            return await self.ui.say("That doesn't look like an event signup, so I'm leaving it alone.")
        await self.propose(ev)

    async def on_calendar_plan(self, item):
        """The owner put something on their own calendar (no email, no signup). Same chore: who should come along?"""
        start = dt.datetime.fromisoformat(item["start_iso"])
        when = start.strftime("%A, %B %-d") + (" (all day)" if item["all_day"] else start.strftime(", %-I:%M %p"))
        await self.ui.say(f"Spotted something new on your calendar: \"{item['name']}\", {when}. Let me think about who'd make it better...")
        ev = {"name": item["name"], "when_text": when, "where": item["where"] or "place not set yet", "url": "",
              "start_iso": item["start_iso"], "end_iso": item["end_iso"], "details": item["notes"][:600],
              "summary": f"A plan {self.owner} put on their own calendar, not a ticketed event: {item['name']}. "
                         "Nobody needs to sign up anywhere; a friend just says yes."}
        await self.propose(ev, calendar_id=item["id"])

    async def propose(self, ev, calendar_id=None):
        self.reset()
        self.calendar_id = calendar_id  # for a plan already on the calendar, friends are added to that same event
        self.event, self.stage = ev, "picking"
        res = await self.ask("pick", event=ev, today=dt.date.today().isoformat())
        picks = res["picks"]
        self.picks = {p["name"]: p["reason"] for p in picks if p["name"] in self.contacts}
        opener = (res.get("opener") or f"You're in for {ev['name']}. Nice.").strip()
        head = f"{opener}\n\n{ev['name']}\n{ev['when_text']} · {ev['where']}\n\n"
        ev = self.event
        if not self.picks:
            self.stage = "idle"
            return await self.ui.say(f"You're in for {ev['name']}.\n\nHonestly, nobody in your contacts jumps out for this one, and I'd rather suggest no one than push a weak invite. Go enjoy it.")
        body = "\n\n".join(f"{i}. {p['name']} ({p.get('why', 'good fit')})\n{p['reason']}" for i, p in enumerate(picks, 1)
                           if p["name"] in self.picks)
        left = [d for d in (res.get("left_out") or []) if d.get("name")]
        if left:
            body += "\n\nSkipped on purpose, so you don't have to wonder:\n" + "\n".join(f"· {d['name']}: {str(d.get('reason') or 'not a fit')[:90]}" for d in left)
        self.pick_text = head + "Here's who I'd bring along, and what it could do for you two:\n\n" + body + "\n\nWho feels right? Tap as many as you like, or just tell me, typed or by voice."
        self.pick_msg = await self.ui.say(self.pick_text, self.pick_buttons())

    def pick_buttons(self):
        rows = [[(("✓ " if n in self.chosen else "") + n, f"tog:{n}")] for n in self.picks]
        if self.chosen:
            rows.append([(f"Write to {' and '.join(self.first(n) for n in self.chosen)}" if len(self.chosen) < 3 else f"Write to all {len(self.chosen)}", "draft:")])
        return rows + [[("I'll go solo this time", "none:")]]

    # ---- owner taps ----
    async def on_button(self, data):
        action, _, name = data.partition(":")
        if action == "none":
            await self.note("declined_all", proposed=self.picks)
            self.stage = "idle"
            return await self.ui.say("All good, solo it is. I won't message anyone. Have a great time.")
        if action == "tog" and self.stage == "picking" and name in self.picks:
            self.chosen.remove(name) if name in self.chosen else self.chosen.append(name)
            return await self.ui.edit(self.pick_msg, self.pick_text, self.pick_buttons())
        if action == "draft" and self.stage == "picking" and self.chosen:
            return await self.make_drafts()
        if action == "go" and self.stage == "drafts":
            return await self.send_all()
        if action == "skipall" and self.stage == "drafts":
            await self.note("skipped_draft", names=list(self.drafts), drafts=self.drafts)
            self.stage = "idle"
            return await self.ui.say("Okay, nothing goes out.")
        if action == "sentall" and self.stage == "drafts":  # tap-to-send mode: the owner pressed send themselves
            return await self.mark_sent()
        if action == "idea":
            return await self.on_idea_decision(name == "yes")
        if action in ("yes", "no") and name in self.people:
            return await self.on_friend_message(name, "Yes, I'm in, I signed up." if action == "yes" else "Sorry, I can't make it.")
        await self.ui.say("That button is no longer active.")

    # ---- owner types or speaks ----
    async def on_text(self, text, hint=None):
        if text.startswith("http"):
            return await self.on_signup(url=text.split()[0])
        if self.stage in ("picking", "drafts"):
            names = list(self.picks) if self.stage == "picking" else list(self.drafts)
            r = await self.ask("owner_says", stage=self.stage, text=text, names=names)
            said = [n for n in r.get("names") or [] if n in names]
            act = r.get("action")
            if act == "cancel":
                return await self.on_button("none:")
            if self.stage == "picking" and act in ("choose", "go") and (said or self.chosen):
                self.chosen = said or self.chosen
                return await self.make_drafts()
            if self.stage == "drafts":
                if act == "go":
                    return await self.send_all()
                if act == "drop" and said:
                    for n in said:
                        self.drafts.pop(n, None)
                    self.chosen = [n for n in self.chosen if n in self.drafts]
                    await self.note("skipped_draft", names=said)
                    if not self.drafts:
                        self.stage = "idle"
                        return await self.ui.say("Okay, nothing goes out.")
                    return await self.show_drafts("Dropped " + ", ".join(self.first(n) for n in said) + ".")
                if act == "feedback":
                    before = dict(self.drafts)
                    await self.ui.say("Good call. Reworking them...")
                    self.drafts = (await self.ask("draft_all", event=self.event, people=[self.public(n) for n in self.drafts],
                                                  instruction=r.get("instruction") or text, previous=before))["drafts"]
                    await self.note("edited_draft", instruction=text, before=before, after=self.drafts)
                    return await self.show_drafts(await self.learn_now(r.get("instruction") or text, before))
            return await self.ui.say("I didn't catch that. " + ("Tap names or tell me who to bring." if self.stage == "picking"
                                                               else "Say \"go ahead\" or tell me what to change."))
        if self.stage == "out" and self.idea and self.idea["status"] == "pending":
            low = text.lower().strip()
            no = low.startswith(("no", "nah", "skip", "not ", "pass", "rather not", "don't", "dont", "i can't", "can't"))
            return await self.on_idea_decision(not no, text)
        if self.stage == "out" and self.pending_q and not self.handoff:
            return await self.owner_answers(text)
        if self.stage == "out" and self.handoff:  # tap-to-send mode: the owner relays what a friend said
            waiting = [n for n, p in self.people.items() if p["state"] not in ("declined",)]
            if waiting:
                name = next((n for n in waiting if self.first(n).lower() in (hint or "").lower()), waiting[-1])
                return await self.on_friend_message(name, text)
        await self.ui.say("Send me an event link, say \"check my email\", or sign up for something and I'll notice.")

    # ---- drafts ----
    async def make_drafts(self):
        self.stage = "drafts"
        await self.note("picked", names=self.chosen, reasons={n: self.picks[n] for n in self.chosen},
                        not_picked=[n for n in self.picks if n not in self.chosen])
        await self.ui.say("Love it. Writing to " + " and ".join(self.first(n) for n in self.chosen) + " the way you'd say it...")
        self.drafts = (await self.ask("draft_all", event=self.event, people=[self.public(n) for n in self.chosen]))["drafts"]
        self.drafts = {n: t for n, t in self.drafts.items() if n in self.chosen}
        await self.show_drafts()

    async def learn_now(self, instruction, before):
        """The learning loop, live: a lasting preference in the owner's feedback becomes a lesson the brain reads from now on."""
        try:
            r = await self.ask("learn_from_edit", instruction=instruction, before=before, after=self.drafts)
            if not r.get("lesson"):
                return ""
            with (APP / "lessons.md").open("a") as fh:
                fh.write(f"\n- [draft] {r['lesson'].strip()} (learned live {dt.datetime.now():%Y-%m-%d %H:%M} from the owner's feedback)")
            return f"Noted for next time: {r.get('said_to_owner') or r['lesson']}. I've applied it here and saved it as a lesson."
        except Exception:
            return ""

    async def show_drafts(self, lead=""):
        body = "\n\n".join(f"To {n}:\n{t}" for n, t in self.drafts.items())
        scope = ("\n\nSay go and these go out from " + self.via + ", word for word. From there I've got it: I'll answer "
                 "their questions from the event page, get whoever says yes what they need, and keep everyone in sync. "
                 "I'll only tap you for new ideas (coffee before?) or anything that's really your call.")
        body = "Here's what I'd send. Have a look:\n\n" + body
        if self.handoff:
            rows = [[(f"Open chat with {self.first(n)}", self.sender.link(self.contacts[n], t))] for n, t in self.drafts.items()]
            return await self.ui.say((lead + "\n\n" if lead else "") + body + "\n\nOpen each chat and press send, then tell me.",
                                     rows + [[("I sent them", "sentall:"), ("Skip", "skipall:")]])
        await self.ui.say((lead + "\n\n" if lead else "") + body + scope + "\n\nHappy with these? Say \"go ahead\", or tell me what to tweak, typed or by voice.",
                          [[(f"Send all {len(self.drafts)}" if len(self.drafts) > 1 else "Send", "go:"), ("Skip", "skipall:")]])

    async def send_all(self):
        sent, failed = [], []
        for name, text in self.drafts.items():
            self.people[name] = {"state": "invited", "thread": []}
            try:
                await self.send_to(name, text)
                sent.append(name)
            except Exception as e:
                self.people.pop(name)
                failed.append(f"{self.first(name)} ({str(e)[:80]})")
        self.stage = "out"
        # Demo: when several made-up contacts are played by one real person (same chat), every invite is delivered
        # there, but only the last one stays a live conversation. The others are parked: no follow-ups, no replies read.
        parked, seen = [], set()
        for n in reversed(sent):
            dest = (self.contacts[n].get("telegram") or self.contacts[n].get("phone") or n).lower()
            if dest in seen:
                self.people[n]["state"] = "parked"
                parked.append(n)
            seen.add(dest)
        await self.note("approved_and_sent", names=sent, final={n: self.drafts[n] for n in sent})
        msg = ("Done. Sent to " + " and ".join(self.first(n) for n in sent) + f" from {self.via}, word for word. "
               "I'll keep an eye on just those chats and tell you the moment someone answers.") if sent else "Nothing went out."
        if parked:
            live = next(n for n in reversed(sent) if n not in parked)
            msg += (f" Demo note: these all landed in one person's chat, so from here I treat replies there as "
                    f"{self.first(live)}'s and coordinate only with {self.first(live)}.")
        if failed:
            msg += " Could not send to: " + "; ".join(failed) + "."
        await self.ui.say(msg)

    async def mark_sent(self):
        for name, text in self.drafts.items():
            self.people[name] = {"state": "invited", "thread": [{"from": self.owner, "text": text}]}
        self.stage = "out"
        await self.note("approved_and_sent", names=list(self.drafts), final=self.drafts)
        await self.ui.say("Good. Forward me what they answer, or tap one.",
                          [[(f"{self.first(n)} is in", f"yes:{n}"), (f"{self.first(n)} can't", f"no:{n}")] for n in self.drafts])

    # ---- a friend writes back (only people who were sent an approved invite reach this) ----
    # After the owner's go-ahead the agent runs the routine itself. The owner is asked only when a friend brings
    # a new idea or something the event facts don't settle.
    def active(self, but=None):
        return [n for n, p in self.people.items() if p["state"] not in ("declined", "parked") and n != but]

    async def write(self, name, purpose):
        msg = (await self.ask("compose", event=self.event, contact=self.public(name), purpose=purpose,
                              coming=self.coming(but=name), thread=self.people[name]["thread"][-6:]))["message"]
        await self.send_to(name, msg)
        return msg

    async def on_friend_message(self, who, text):
        names = [who] if isinstance(who, str) else list(who)
        names = [n for n in names if n in self.people and self.people[n]["state"] not in ("declined", "parked")]
        if not names:
            return
        name = max(names, key=lambda n: self.last_out.get(n, 0))  # one teammate may play several friends in a demo
        p, fn = self.people[name], self.first(name)
        p["thread"].append({"from": fn, "text": text})
        idea = self.idea if self.idea and name in self.idea["asked"] and name not in self.idea["answers"] else None
        r = await self.ask("friend_turn", event=self.event, contact=self.public(name), state=p["state"],
                           thread=p["thread"][-8:], reply=text, coming=self.coming(but=name),
                           open_idea=idea["text"] if idea else None)
        kind, answer = r.get("kind"), (r.get("reply_to_friend") or "").strip()
        new_idea = (r.get("idea") or "").strip() if kind not in ("idea_yes", "idea_no") else ""
        auto = not self.handoff
        said = f"{fn}: \"{text[:300]}\""
        lines = []

        if kind == "declined":
            p["state"] = "declined"
            await self.note("friend_declined", name=name, invite=self.drafts.get(name), reply=text)
            if answer and auto:
                await self.send_to(name, answer)
            return await self.ui.say(f"{fn} can't make it. I've closed that one out.")

        if (kind == "joined" or r.get("coming")) and kind != "declined" and p["state"] == "invited":
            p["state"] = "joined"
            cal = await self.add_to_calendar(name)
            if auto:
                await self.write(name, "They just said they are coming. Confirm warmly in one line and give them what they "
                                       "need to show up: day, time, place, and anything the event facts say to bring or do "
                                       "beforehand. Mention who else is coming, by first name, if anyone. If they also suggested "
                                       "something new, do not accept or refuse it; say you will get back to them on that."
                                       + (f" Also answer this: {answer}" if answer and not new_idea else ""))
            lines.append(f"{fn} is in. {cal}" + (" I sent the details they need." if auto else ""))
        elif kind in ("idea_yes", "idea_no") and idea:
            idea["answers"][name] = kind == "idea_yes"
            if answer and auto:
                await self.send_to(name, answer)
            lines.append(self.idea_summary())
        elif answer and auto and not r.get("needs_owner") and not new_idea:  # routine: answered without bothering the owner
            await self.send_to(name, answer)
            await self.note("auto_answered", name=name, question=text, answer=answer)
            lines.append(f"{fn} asked about the event; I answered: \"{answer}\"")
        elif not new_idea:
            self.pending_q = name
            return await self.ui.say(f"{said}\nThis needs you. Tell me what to say (text or voice) and I'll pass it on.")

        if new_idea:
            self.idea = {"text": new_idea, "by": name, "status": "pending", "asked": [], "answers": {}}
            if answer and auto and p["state"] != "joined":
                await self.send_to(name, answer)
            lines.append(f"{said}\nNew idea from {fn}: {new_idea}\nDo you want to do it? If yes, I'll tell {fn} and ask the others if they want in.")
            return await self.ui.say("\n\n".join(lines), [[("Yes, do it", "idea:yes"), ("No", "idea:no")]])
        if lines:
            await self.ui.say("\n".join(lines))

    async def on_idea_decision(self, yes, extra=""):
        idea = self.idea
        if not idea or idea["status"] != "pending":
            return await self.ui.say("There's nothing waiting on you right now.")
        by, fb = idea["by"], self.first(idea["by"])
        await self.note("idea_decision", idea=idea["text"], by=by, accepted=yes, owner_said=extra)
        if not yes:
            idea["status"] = "declined"
            await self.write(by, f"They suggested: {idea['text']}. {self.owner} would rather not this time. Say so kindly and "
                                 "keep the main plan." + (f" {self.owner} said: {extra}" if extra else ""))
            return await self.ui.say(f"Okay. I let {fb} know, kindly.")
        idea["status"] = "open"
        await self.write(by, f"They suggested: {idea['text']}. {self.owner} is up for it. Say yes and confirm the specifics "
                             "they proposed." + (f" {self.owner} said: {extra}" if extra else ""))
        others = self.active(but=by)
        for n in others:
            await self.write(n, f"{fb} suggested this for the group: {idea['text']}. {self.owner} is in. Ask if they want to "
                                "join that too; make clear it is optional and the main plan stands either way.")
            idea["asked"].append(n)
        await self.ui.say(f"Told {fb} you're in." + (" Asked " + ", ".join(self.first(n) for n in others) + " if they want to join."
                                                      if others else " Nobody else to ask yet."))

    def idea_summary(self):
        idea = self.idea
        yes = [self.first(idea["by"])] + [self.first(n) for n, v in idea["answers"].items() if v]
        no = [self.first(n) for n, v in idea["answers"].items() if not v]
        wait = [self.first(n) for n in idea["asked"] if n not in idea["answers"]]
        s = f"{idea['text'].rstrip('.')}: you, " + ", ".join(yes) + "."
        if no:
            s += " Skipping it: " + ", ".join(no) + "."
        return s + (" Waiting on: " + ", ".join(wait) + "." if wait else " Everyone has answered.")

    async def owner_answers(self, text):
        """The owner's answer to something a friend asked; the agent phrases it and passes it on."""
        name, self.pending_q = self.pending_q, None
        msg = await self.write(name, f"Answer their last message with what {self.owner} just said, written straight to the friend (the friend is 'you'), keeping {self.owner}'s meaning "
                                     f"exactly: \"{text}\"")
        await self.ui.say(f"Passed on to {self.first(name)}: \"{msg}\"")

    async def add_to_calendar(self, name):
        if not (self.mail.connected() and getattr(self.mail, "calendar_connected", lambda: False)()):
            return "Calendar isn't connected, so no invite went out."
        email = self.contacts[name].get("email") or ""
        try:
            if not self.calendar_id:
                ev = self.event
                note = "\n\n".join(x for x in (
                    ev.get("summary") or "",
                    "When: " + (ev.get("when_text") or ""),
                    "Where: " + (ev.get("where") or ""),
                    ("Good to know:\n" + ev["details"]) if ev.get("details") else "",
                    f"Going together: {self.owner} and " + ", ".join(self.coming() or [self.first(name)]),
                ) if x.strip())
                made = await asyncio.to_thread(self.mail.create_calendar_event, self.event, [email] if email else [], note)
                self.calendar_id = made["id"]
            elif email:
                await asyncio.to_thread(self.mail.add_calendar_guests, self.calendar_id, [email])
            return (f"It's on your Google Calendar and Google sent {self.first(name)} the invite." if email
                    else f"It's on your Google Calendar (no email on file for {self.first(name)}).")
        except Exception as e:
            return f"The calendar step failed ({type(e).__name__}); everything else is fine."
