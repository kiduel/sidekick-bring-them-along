"""Sidekick, live. Run:  python host/run.py

Two Telegram connections, both on this (trusted) side, neither visible to the brain:
  - the Sidekick BOT: the private thread between you and the agent (picks, drafts, buttons)
  - YOUR OWN ACCOUNT: used for exactly two things:
        send(contact, text)  -> only called after you tap Send on that exact text
        read replies         -> only from people you sent an approved invite to
Gmail: reads event-confirmation emails, sends the calendar invite.
"""
import asyncio
import os
import pathlib
import sys

sys.path.insert(0, os.path.dirname(__file__))
from telethon import Button, TelegramClient, events

import gmail_client as mail
from brain_client import Brain
from flow import Flow

SECRETS = pathlib.Path(__file__).resolve().parent.parent / ".secrets"
API_ID, API_HASH = int(os.environ["TELEGRAM_API_ID"]), os.environ["TELEGRAM_API_HASH"]
POLL_SECONDS = 20


class BotUI:
    def __init__(self, bot, owner_id):
        self.bot, self.owner_id = bot, owner_id

    async def say(self, text, buttons=None):
        rows = [[Button.inline(label, data.encode()) for label, data in row] for row in buttons] if buttons else None
        await self.bot.send_message(self.owner_id, text, buttons=rows, link_preview=False)


class OwnAccountSender:
    """The only door to the owner's account. Flow calls it only after a Send tap."""
    def __init__(self, user):
        self.user, self.watching = user, {}  # telegram user id -> contact name

    async def send(self, contact, text):
        # Made-up contacts have no handle: in the demo a teammate plays whoever gets picked.
        handle = contact.get("telegram") or os.environ.get("DEMO_FRIEND_TELEGRAM")
        if not handle:
            raise RuntimeError(f"no Telegram handle for {contact['name']} (set one in contacts.json or DEMO_FRIEND_TELEGRAM)")
        who = await self.user.get_entity(handle)
        await self.user.send_message(who, text, link_preview=False)
        self.watching[who.id] = contact["name"]


async def main():
    user = TelegramClient(str(SECRETS / "tg_user"), API_ID, API_HASH)
    await user.connect()
    if not await user.is_user_authorized():
        sys.exit("Your Telegram account isn't signed in yet. Run:  python host/tg_login.py")
    me = await user.get_me()
    bot = TelegramClient(str(SECRETS / "tg_bot"), API_ID, API_HASH)
    await bot.start(bot_token=os.environ["TELEGRAM_BOT_TOKEN"])
    bot_me = await bot.get_me()

    print("starting the smol machine...")
    brain = await asyncio.to_thread(Brain(owner=me.first_name).start)
    print("machine check:", brain.probe())
    sender = OwnAccountSender(user)
    flow = Flow(brain, BotUI(bot, me.id), sender, mail, me.first_name)
    busy = asyncio.Lock()  # one step at a time keeps the thread readable

    async def step(coro):
        async with busy:
            try:
                await coro
            except Exception as e:
                await flow.ui.say(f"Something went wrong on my side ({type(e).__name__}: {str(e)[:200]}). Nothing was sent.")

    @bot.on(events.NewMessage(incoming=True))
    async def owner_text(ev):
        if ev.sender_id != me.id:
            return  # the bot answers its owner only
        text = ev.raw_text.strip()
        if text == "/start":
            return await flow.ui.say("I'm watching for event confirmations. Sign up for something, or send me an event link.")
        if text == "/check":
            return await step(check_mail(force=True))
        await step(flow.on_text(text))

    @bot.on(events.CallbackQuery)
    async def owner_tap(ev):
        if ev.sender_id != me.id:
            return
        await ev.answer()
        await step(flow.on_button(ev.data.decode()))

    @user.on(events.NewMessage(incoming=True))
    async def friend_reply(ev):
        name = sender.watching.get(ev.sender_id)
        if name and ev.is_private:  # everything else in the account is ignored, unread
            await step(flow.on_friend_message(name, ev.raw_text))

    seen = set()

    async def check_mail(force=False):
        if not mail.connected():
            if force:
                await flow.ui.say("Gmail isn't connected yet.")
            return
        found = await asyncio.to_thread(mail.find_confirmations)
        fresh = [m for m in found if m["id"] not in seen]
        seen.update(m["id"] for m in found)
        target = fresh[0] if fresh else (found[0] if force and found else None)
        if target:
            await flow.on_signup(email={k: target[k] for k in ("from", "subject", "date", "text")})
        elif force:
            await flow.ui.say("No event confirmation in your inbox from the last two days.")

    async def mail_loop():
        if mail.connected():
            seen.update(m["id"] for m in await asyncio.to_thread(mail.find_confirmations))  # old mail is not news
        while True:
            await asyncio.sleep(POLL_SECONDS)
            await step(check_mail())

    await user.send_message(bot_me.username, "/start")  # opens the thread so the bot may write to you
    print(f"Sidekick is live as @{bot_me.username} for {me.first_name}. Ctrl-C to stop.")
    try:
        await asyncio.gather(mail_loop(), bot.run_until_disconnected(), user.run_until_disconnected())
    finally:
        await asyncio.to_thread(brain.stop)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
