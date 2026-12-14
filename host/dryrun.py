"""Walk the whole flow with a pretend owner and a pretend friend. Nothing is sent anywhere:
the 'sender' and 'mail' here only print. The brain is real (smol machine unless BRAIN=local).

  python host/dryrun.py [event-url]
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from brain_client import Brain
from flow import Flow, make_ics


class PrintUI:
    async def say(self, text, buttons=None):
        print("\n[BOT -> owner]", text)
        if buttons:
            print("   buttons:", " | ".join(label for row in buttons for label, _ in row))


class PrintSender:
    async def send(self, contact, text):
        print(f"\n[OWNER'S ACCOUNT -> {contact['name']}] {text}")


class PrintMail:
    def connected(self): return True
    def my_address(self): return "owner@example.com"
    def send_invite(self, to, subject, body, ics):
        print(f"\n[EMAIL to {to}] {subject}\n" + "\n".join("   " + l for l in ics.splitlines()[:12]))


async def main(url):
    brain = Brain(owner="Kidus").start()
    try:
        print("machine check:", brain.probe())
        f = Flow(brain, PrintUI(), PrintSender(), PrintMail(), "Kidus")
        email = {"from": "Luma <noreply@lu.ma>", "subject": "Registration confirmed: Personal Agents Hackathon",
                 "text": "You're in. Personal Agents Hackathon, Sunday Dec 13 2026, 9:00 AM - 7:30 PM PST, Frontier Tower, San Francisco."}
        await f.on_signup(email=email, url=url)
        name = next(iter(f.picks))
        print(f"\n>>> owner taps [{name}]");                     await f.on_button(f"pick:{name}")
        print("\n>>> owner taps [Edit]");                        await f.on_button(f"edit:{name}")
        print("\n>>> owner types: shorter, and say I can pick him up"); await f.on_text("shorter, and say I can pick him up")
        print("\n>>> owner taps [Send as me]");                  await f.on_button(f"send:{name}")
        print(f"\n>>> {name} replies: what time does it start?"); await f.on_friend_message(name, "what time does it start?")
        print(f"\n>>> {name} replies: ok I just signed up, see you there"); await f.on_friend_message(name, "ok I just signed up, see you there")
        print("\n>>> owner taps [Send as me]");                  await f.on_button(f"fusend:{name}")
        print("\n>>> someone not invited writes in");            await f.on_friend_message("Dee", "hey can I come?")
        print("\nrun id:", brain.run_id)
    finally:
        brain.stop()


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else None))
