"""SIMULATED owner. Produces real feedback traces without Telegram, so the learning loop has
something to learn from before a live run exists.

Nothing is sent anywhere: the sender and the mailer only print. The brain is real, so every
pick, draft and piece of feedback lands in traceroot like a live run would. The run id starts
with "sim-" so these traces can always be told apart from a real owner's.

The scripted owner edits drafts the way eval/owner_style.md says the owner writes. The brain
never sees that file; it only sees the edits.

  python host/simulate_owner.py
"""
import asyncio
import os
import re
import sys

sys.path.insert(0, os.path.dirname(__file__))
from brain_client import Brain
from flow import Flow

OWNER = os.environ.get("OWNER_NAME", "Kidus")
# Two events that are NOT in eval/scenarios.json, so the eval is not graded on what was practised here.
SIGNUPS = [
    {"from": "Luma <noreply@lu.ma>", "subject": "Registration confirmed: Agents and Evals Meetup",
     "date": "Sun, 13 Dec 2026 12:10:00 -0800",
     "text": "You're in. Agents and Evals Meetup. Tuesday Jan 12 2027, 6:30 PM - 9:00 PM PST. SoMa, San Francisco (venue shared on the day). "
             "Short talks from people building and evaluating AI agents, then demos and pizza. Bring a friend."},
    {"from": "Eventbrite <noreply@eventbrite.com>", "subject": "Your ticket: Beginner Bouldering Social",
     "date": "Sun, 13 Dec 2026 12:20:00 -0800",
     "text": "Order confirmed. Beginner Bouldering Social, Saturday Jan 23 2027, 10:00 AM - 1:00 PM, Mission Cliffs climbing gym, San Francisco. "
             "A relaxed morning of easy bouldering with coaching for first-timers. Shoes included. Friends welcome."},
]
FILLER = re.compile(r"no pressure|no worries|no stress|feel free|if you'?re free|if you’re free", re.I)
OFFER = re.compile(r"pick you up|give you a (ride|lift)|ride|meet (you )?(at|by|outside)|save you a seat|walk over|go together|grab .{0,25}(before|after)", re.I)
FLATTERY = re.compile(r"right up your alley|perfect for you|made for you|you'?d love", re.I)


def sentences(text):
    text = re.sub(r"https?://\S+", "", text)
    return len([s for s in re.split(r"(?<=[.?])\s+|\n+", text.strip()) if re.search(r"\w", s)])


def what_the_owner_would_say(name, msg):
    """The owner's edit, as one chat message. None means: fine, send it."""
    asks = []
    if len(msg) > 200 or sentences(msg) > 2:
        asks.append("Too long. Two sentences max, under 200 characters.")
    if FILLER.search(msg):
        asks.append("Cut the 'no pressure' / 'no worries' line, I never talk like that. End on a plain question.")
    if FLATTERY.search(msg):
        asks.append("Drop the 'right up your alley' kind of line, just say the reason plainly.")
    if not OFFER.search(msg):
        asks.append("Add one concrete offer so yes is easy: I can pick them up, or we meet at the door.")
    parts = name.split()
    if len(parts) > 1 and parts[-1].lower() in msg.lower() and not name.lower().startswith(("aunt", "uncle", "dr.")):
        asks.append("First name only.")
    return " ".join(asks) or None


class UI:
    async def say(self, text, buttons=None):
        print("\n[BOT -> simulated owner]", text)
        if buttons:
            print("   buttons:", " | ".join(label for row in buttons for label, _ in row))


class Sender:
    async def send(self, contact, text):
        print(f"\n[NOT SENT, simulation: would go from the owner's account to {contact['name']}] {text}")


class Mail:
    def connected(self): return True
    def my_address(self): return "owner@example.com"
    def send_invite(self, to, subject, body, ics):
        print(f"\n[NOT SENT, simulation: calendar invite '{subject}' to {to}]")


async def one_event(f, email):
    await f.on_signup(email=email)
    names = list(f.picks)
    if not names:
        return
    # The owner invites the people they are close to and passes on the weakest suggestion.
    ranked = sorted(names, key=lambda n: (-f.contacts[n].get("closeness", 0), names.index(n)))
    invite, passed = ranked[:2], (ranked[-1] if len(ranked) >= 3 else None)
    for name in invite:
        print(f"\n>>> simulated owner taps [{name}]")
        await f.on_button(f"pick:{name}")
        for _ in range(3):  # the owner keeps asking until it reads like them, three tries at most
            ask = what_the_owner_would_say(name, f.drafts[name]["text"])
            if not ask:
                break
            print(f"\n>>> simulated owner taps [Edit] and types: {ask}")
            await f.on_button(f"edit:{name}")
            await f.on_text(ask)
        print("\n>>> simulated owner taps [Send as me]")
        await f.on_button(f"send:{name}")
    if passed:
        print(f"\n>>> simulated owner taps [{passed}], reads the draft, taps [Skip] (barely knows them)")
        await f.on_button(f"pick:{passed}")
        await f.on_button(f"skip:{passed}")
    first = invite[0]
    print(f"\n>>> simulated friend {first} replies: I'm in, just signed up")
    await f.on_friend_message(first, "I'm in, just signed up")
    if first in f.followups:
        ok = len(f.followups[first]) <= 140 and not FILLER.search(f.followups[first])
        print(f"\n>>> simulated owner taps [{'Send as me' if ok else 'Skip'}] on the hangout suggestion")
        await f.on_button(f"{'fusend' if ok else 'fuskip'}:{first}")


async def main():
    brain = Brain(owner=OWNER)
    brain.run_id = "sim-" + brain.run_id
    brain.start()
    try:
        print(f"SIMULATED OWNER RUN  run id {brain.run_id}  brain: {brain.mode}")
        for email in SIGNUPS:
            print("\n" + "=" * 70 + f"\n{email['subject']}\n" + "=" * 70)
            await one_event(Flow(brain, UI(), Sender(), Mail(), OWNER), email)
        print(f"\nrun id: {brain.run_id}   next: python host/learn.py")
    finally:
        brain.stop()


if __name__ == "__main__":
    asyncio.run(main())
