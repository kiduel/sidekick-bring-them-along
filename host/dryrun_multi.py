"""Scripted run of the multi-friend flow with a pretend owner and pretend friends. Nothing is sent anywhere.
  BRAIN=local python host/dryrun_multi.py [event-url]
"""
import asyncio, os, sys
sys.path.insert(0, os.path.dirname(__file__))
from brain_client import Brain
from flow_multi import MultiFlow


class UI:
    n = 0
    async def say(self, text, buttons=None):
        UI.n += 1
        print(f"\n[bot -> owner]\n{text}")
        if buttons:
            print("  buttons:", " | ".join(label for row in buttons for label, _ in row))
        return UI.n
    async def edit(self, mid, text, buttons):
        print("  [buttons now]:", " | ".join(label for row in buttons for label, _ in row))


class Sender:
    label = "your own account"
    async def send(self, contact, text):
        print(f"\n[SENT as owner -> {contact['name']}]\n{text}")


class Mail:
    def connected(self): return True
    def calendar_connected(self): return True
    def create_calendar_event(self, event, emails, note=""):
        print(f"\n[calendar] created '{event['name']}' with guests {len(emails)}"); return {"id": "x", "link": ""}
    def add_calendar_guests(self, eid, emails):
        print(f"\n[calendar] added {len(emails)} guest(s)"); return emails


async def main():
    url = sys.argv[1] if len(sys.argv) > 1 else "https://luma.com/dfwf"
    brain = Brain(owner="Kidus"); brain.start()
    f = MultiFlow(brain, UI(), Sender(), Mail(), "Kidus")
    for n, c in f.contacts.items():
        c["telegram"] = "@" + n.replace(" ", "")  # in the dry run every pretend friend has their own chat
    async def owner(t): print(f"\n[owner says] {t}"); await f.on_text(t)
    async def friend(n, t): print(f"\n[{n} writes] {t}"); await f.on_friend_message([n], t)
    try:
        await f.on_signup(url=url)
        names = list(f.picks)[:2]
        await f.on_button(f"tog:{names[0]}")
        await owner(f"let's bring {names[0].split()[0]} and {names[1].split()[0]}")
        await owner("make them a bit shorter")
        await owner("looks good, go ahead")
        a, b = names
        await friend(a, "Sounds cool. What time does it start and what should I bring?")
        await friend(b, "I'm in, signed up just now")
        await friend(a, "Ok I'm in too. Want to grab coffee 30 min before?")
        await owner("yes let's do it")
        await friend(b, "Coffee sounds good, count me in")
        await friend(a, "Can you lend me 40 bucks for the train?")
        await owner("tell him sure, I'll venmo him tonight")
    finally:
        brain.stop()

asyncio.run(main())
