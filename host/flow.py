"""The Sidekick flow: signup -> picks -> approved invite -> friend's yes -> calendar + hangout.

Three human yeses, enforced here and nowhere else:
  1. the owner taps who to invite          (nobody is contacted who wasn't tapped)
  2. the owner taps Send on each draft     (nothing is sent that wasn't shown)
  3. the friend decides                    (we only react to their own reply)

`ui` talks to the owner, `sender` sends as the owner, `mail` sends the calendar invite.
The brain (in the smol machine) only ever proposes.
"""
import asyncio
import datetime as dt
import json
import os
import pathlib
import uuid

APP = pathlib.Path(__file__).resolve().parent.parent / "app"


def make_ics(event, organizer_email, organizer_name, attendees):
    def z(iso):
        return dt.datetime.fromisoformat(iso).astimezone(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    esc = lambda s: str(s or "").replace("\\", "\\\\").replace(",", "\\,").replace(";", "\\;").replace("\n", "\\n")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Sidekick//EN", "METHOD:REQUEST", "BEGIN:VEVENT",
             f"UID:{uuid.uuid4()}@sidekick", "DTSTAMP:" + dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ"),
             "DTSTART:" + z(event["start_iso"]), "DTEND:" + z(event["end_iso"]),
             "SUMMARY:" + esc(event["name"]), "LOCATION:" + esc(event.get("where")),
             "DESCRIPTION:" + esc(event.get("url") or ""),
             f"ORGANIZER;CN={esc(organizer_name)}:mailto:{organizer_email}"]
    lines += [f"ATTENDEE;CN={esc(n)};RSVP=TRUE:mailto:{e}" for n, e in attendees]
    lines += ["END:VEVENT", "END:VCALENDAR"]
    return "\r\n".join(lines) + "\r\n"


class Flow:
    def __init__(self, brain, ui, sender, mail, owner_name):
        self.brain, self.ui, self.sender, self.mail, self.owner = brain, ui, sender, mail, owner_name
        self.event = None
        self.picks = {}      # name -> reason (what the brain proposed)
        self.drafts = {}     # name -> {"text", "edits", "status"}
        self.followups = {}  # name -> hangout text awaiting approval
        self.editing = None  # name whose draft is waiting for an edit instruction
        self.contacts = {c["name"]: c for c in json.loads((APP / "contacts.json").read_text())}

    async def ask(self, op, **kw):
        return await asyncio.to_thread(self.brain.call, op, **kw)

    async def note(self, kind, **detail):
        try:
            await self.ask("feedback", kind=kind, detail={"event": (self.event or {}).get("name"), **detail})
        except Exception:
            pass  # learning signal must never break the chore

    # ---- trigger ----
    async def on_signup(self, email=None, url=None, asked=False):
        await self.ui.say(f"Found this in your Gmail: \"{email['subject'][:80]}\". Reading the event page..." if asked and email
                          else "Looking at what you just signed up for...")
        ev = await self.ask("understand_signup", email=email, url=url, asked=asked, today=dt.date.today().isoformat())
        if not ev.get("is_event_signup"):
            return await self.ui.say("That doesn't look like an event signup, so I'm leaving it alone.")
        self.event, self.drafts, self.followups, self.editing = ev, {}, {}, None
        picks = (await self.ask("pick", event=ev, today=dt.date.today().isoformat()))["picks"]
        self.picks = {p["name"]: p["reason"] for p in picks}
        head = f"You're in: {ev['name']}\n{ev['when_text']} · {ev['where']}\n\n"
        if not picks:
            return await self.ui.say(head + "I don't see anyone in your contacts with a real reason to come, so I won't suggest anyone.")
        body = "\n\n".join(f"{i}. {p['name']} ({p.get('why', 'good fit')})\n{p['reason']}" for i, p in enumerate(picks, 1))
        await self.ui.say(head + "Want to bring someone? Tap a name and I'll draft the invite for you to check.\n\n" + body,
                          [[(n, f"pick:{n}")] for n in self.picks] + [[("Not this time", "none")]])

    # ---- owner taps ----
    async def on_button(self, data):
        action, _, name = data.partition(":")
        if action == "none":
            await self.note("declined_all", proposed=self.picks)
            return await self.ui.say("No problem, I won't contact anyone.")
        if name not in self.picks:
            return await self.ui.say("I can only act on people I suggested for this event.")
        contact = self.contacts[name]
        d = self.drafts.get(name)
        if action == "pick":
            if d:
                return await self.ui.say(f"{name} already has a draft above.")
            await self.note("picked", name=name, reason=self.picks[name],
                            not_picked_yet=[n for n in self.picks if n != name and n not in self.drafts])
            await self.ui.say(f"Drafting for {name}...")
            msg = (await self.ask("draft", event=self.event, contact=contact))["message"]
            self.drafts[name] = {"text": msg, "edits": 0, "status": "pending"}
            return await self.show_draft(name)
        if action == "edit" and d and d["status"] == "pending":
            self.editing = name
            return await self.ui.say(f"What should I change in {name}'s message?")
        if action == "skip" and d and d["status"] == "pending":
            d["status"] = "skipped"
            await self.note("skipped_draft", name=name, draft=d["text"])
            return await self.ui.say(f"Okay, nothing goes to {name}.")
        if action == "send" and d and d["status"] == "pending":
            d["status"] = "sending"
            try:
                await self.sender.send(contact, d["text"])
            except Exception as e:
                d["status"] = "pending"
                return await self.ui.say(f"I couldn't send to {name}: {e}")
            d["status"] = "sent"
            await self.note("approved_and_sent", name=name, final=d["text"], edits=d["edits"])
            return await self.ui.say(f"Sent to {name} from {self.via}, exactly as shown. "
                                     f"I'll watch only your chat with {name} for the answer.")
        if action == "sent" and d and d["status"] == "pending":  # handoff mode: the owner pressed send themselves
            d["status"] = "sent"
            await self.note("approved_and_sent", name=name, final=d["text"], edits=d["edits"])
            return await self.ui.say(f"Good. When {name} answers, forward me the reply or tap one.",
                                     [[(f"{self.first(name)} is in", f"yes:{name}"), (f"{self.first(name)} can't", f"no:{name}")]])
        if action in ("yes", "no") and d and d["status"] == "sent":
            return await self.on_friend_message(name, "Yes, I signed up, see you there." if action == "yes"
                                                else "Sorry, I can't make it.")
        if action in ("fusend", "fuskip", "fusent") and name in self.followups:
            text = self.followups.pop(name)
            if action == "fuskip":
                await self.note("skipped_hangout", name=name, draft=text)
                return await self.ui.say("Okay, skipping that.")
            if action == "fusend":
                await self.sender.send(contact, text)
            await self.note("approved_hangout", name=name, final=text)
            return await self.ui.say(f"Sent to {name}. Have fun.")
        await self.ui.say("That button is no longer active.")

    @property
    def via(self):
        return getattr(self.sender, "label", "your own account")

    @property
    def handoff(self):
        return hasattr(self.sender, "link")

    @staticmethod
    def first(name):
        return name.split()[0]

    async def show_draft(self, name):
        text = self.drafts[name]["text"]
        if self.handoff:
            link = self.sender.link(self.contacts[name], text)
            return await self.ui.say(
                f"Draft for {name}. The first button opens your chat with {self.first(name)} with this text filled in; "
                f"you press send, so it comes from you.\n\n{text}",
                [[(f"Open chat with {self.first(name)} to send", link)],
                 [("I sent it", f"sent:{name}"), ("Edit", f"edit:{name}"), ("Skip", f"skip:{name}")]])
        await self.ui.say(f"Draft for {name}. It goes from {self.via}, only if you tap Send.\n\n{text}",
                          [[("Send as me", f"send:{name}"), ("Edit", f"edit:{name}"), ("Skip", f"skip:{name}")]])

    # ---- owner types ----
    async def on_text(self, text, hint=None):
        if self.editing:
            name, self.editing = self.editing, None
            d = self.drafts[name]
            before = d["text"]
            d["text"] = (await self.ask("draft", event=self.event, contact=self.contacts[name],
                                        instruction=text, previous=before))["message"]
            d["edits"] += 1
            await self.note("edited_draft", name=name, instruction=text, before=before, after=d["text"])
            return await self.show_draft(name)
        if text.startswith("http"):
            return await self.on_signup(url=text.split()[0])
        waiting = [n for n, d in self.drafts.items() if d["status"] == "sent"]
        if self.handoff and waiting:
            name = next((n for n in waiting if self.first(n).lower() in (hint or "").lower()), waiting[-1])
            return await self.on_friend_message(name, text)
        await self.ui.say("Send me an event link, or sign up for something and I'll notice the confirmation email.")

    # ---- friend answers (only people who were sent an approved invite reach this) ----
    async def on_friend_message(self, name, text):
        d = self.drafts.get(name)
        if not d or d["status"] != "sent":
            return
        contact = self.contacts[name]
        r = await self.ask("read_reply", event=self.event, contact=contact, invite=d["text"], reply=text)
        if r["status"] == "joined":
            d["status"] = "joined"
            cal = await self.send_calendar(contact)
            hang = (await self.ask("hangout", event=self.event, contact=contact))["message"]
            self.followups[name] = hang
            if self.handoff:
                return await self.ui.say(f"{name} is in. {cal}\n\nWant to send this too?\n\n{hang}",
                                         [[(f"Open chat with {self.first(name)} to send", self.sender.link(contact, hang))],
                                          [("I sent it", f"fusent:{name}"), ("Skip", f"fuskip:{name}")]])
            return await self.ui.say(f"{name} is in. {cal}\n\nWant to send this too?\n\n{hang}",
                                     [[("Send as me", f"fusend:{name}"), ("Skip", f"fuskip:{name}")]])
        if r["status"] == "declined":
            d["status"] = "declined"
            await self.note("friend_declined", name=name, invite=d["text"], reply=text)
            return await self.ui.say(f"{name} can't make it: {r['summary']} I've stopped watching that chat.")
        await self.ui.say(f"{name} replied: \"{text}\"\nThat one is yours to answer. I'm still waiting for a yes or a no.")

    async def send_calendar(self, contact):
        if not self.mail.connected():
            return "Gmail isn't connected, so no calendar invite went out."
        try:
            me = await asyncio.to_thread(self.mail.my_address)
            to, people = [me], [(self.owner, me)]
            email = contact.get("email") or ""
            if email.endswith("@example.com"):  # made-up contact: a teammate plays them in the demo
                email = os.environ.get("DEMO_FRIEND_EMAIL", "")
            if email:
                to.append(email)
                people.append((contact["name"], email))
            if getattr(self.mail, "calendar_connected", lambda: False)():
                # A real event on the owner's Google Calendar; Google sends the friend the invitation.
                await asyncio.to_thread(self.mail.create_calendar_event, self.event, to[1:],
                                        f"You and {contact['name']} are going together.")
                return (f"It's on your Google Calendar, and Google sent {self.first(contact['name'])} the invite."
                        if len(to) == 2 else
                        f"It's on your Google Calendar (no email on file for {contact['name']}, so no invite went to them).")
            ics = make_ics(self.event, me, self.owner, people)
            body = f"{self.event['name']}\n{self.event['when_text']}\n{self.event['where']}\n{self.event.get('url') or ''}"
            await asyncio.to_thread(self.mail.send_invite, to, f"{self.event['name']} (with {contact['name']})", body, ics)
            return ("Calendar invite emailed to you both." if len(to) == 2
                    else f"Calendar invite emailed to you (no email on file for {contact['name']}).")
        except Exception as e:
            return f"The calendar invite failed ({type(e).__name__}); everything else is fine."
