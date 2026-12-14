"""Sidekick, live. Run:  ./start.sh

Default (needs only the bot token): the agent never touches your Telegram account at all:
  - the Sidekick bot is your private thread with the agent (picks, drafts, buttons)
  - an approved invite becomes a button that opens YOUR chat with the friend, text filled in.
    You press send, so the message is from you and your tap is the approval.
  - when the friend answers you, forward the reply to the bot (or tap "is in" / "can't").
If you have signed your own account in (./start.sh login), it sends the approved text from your account
itself and reads replies only from the people you invited. SEND_MODE=link forces the tap-to-send mode.
SEND_MODE=android sends the approved text as an SMS from your own Android phone instead (httpSMS app).
Gmail: reads event-confirmation emails, sends the calendar invite.
"""
import asyncio
import json
import os
import pathlib
import re
import secrets
import sys
import time
import urllib.parse

sys.path.insert(0, os.path.dirname(__file__))
import httpx

import gmail_client as mail
from brain_client import Brain
from flow_multi import MultiFlow as Flow

ROOT = pathlib.Path(__file__).resolve().parent.parent
OWNER_FILE = ROOT / ".secrets" / "tg_owner.json"
API = "https://api.telegram.org/bot" + os.environ["TELEGRAM_BOT_TOKEN"]
POLL_SECONDS = int(os.environ.get("MAIL_POLL_SECONDS", "30"))  # how often Gmail is checked for a new signup
REMINDER = re.compile(r"reminder|starting (in|soon|tomorrow|today)|starts (in|soon|tomorrow|today)|is (today|tomorrow)|\u23f0", re.I)
# "check my email", "find an event in my gmail", "what did I sign up for" ... all mean: look in Gmail now
CHECK_WORDS = re.compile(r"^(?!http)(?=.*\b(check|look|find|search|scan|what)\b)(?=.*\b(e-?mail|gmail|inbox|events?|sign(ed)? up)\b)", re.I | re.S)


class Bot:
    def __init__(self):
        self.http = httpx.AsyncClient(timeout=40)

    async def call(self, method, **params):
        params = {k: v for k, v in params.items() if v is not None}
        r = (await self.http.post(f"{API}/{method}", json=params)).json()
        if not r.get("ok"):
            raise RuntimeError(f"Telegram {method}: {r.get('description')}")
        return r["result"]


class BotUI:
    def __init__(self, bot, chat_id):
        self.bot, self.chat_id = bot, chat_id

    @staticmethod
    def _markup(buttons):  # a button whose data is a link opens that link; anything else comes back to us as a tap
        return {"inline_keyboard": [[({"text": label, "url": data} if data.startswith("http")
                                      else {"text": label, "callback_data": data[:64]}) for label, data in row]
                                    for row in buttons]}

    async def say(self, text, buttons=None):
        markup = self._markup(buttons) if buttons else None
        sent = await self.bot.call("sendMessage", chat_id=self.chat_id, text=text[:4000], reply_markup=markup,
                                   link_preview_options={"is_disabled": True})
        return sent["message_id"]

    async def edit(self, message_id, text, buttons):
        """Redraw the buttons under a message (used for ticking several names)."""
        try:
            await self.bot.call("editMessageReplyMarkup", chat_id=self.chat_id, message_id=message_id,
                                reply_markup=self._markup(buttons))
        except Exception:
            await self.say(text, buttons)


class HandOff:
    """No sending power at all: it only builds a link that opens the owner's own chat with the text filled in."""
    def link(self, contact, text):
        handle = (contact.get("telegram") or os.environ.get("DEMO_FRIEND_TELEGRAM") or "").strip()
        if not handle:  # no handle known: Telegram's share screen lets the owner pick the chat themselves
            return "https://t.me/share/url?url=" + urllib.parse.quote(text)
        who = handle if handle.startswith("+") else handle.lstrip("@")
        return f"https://t.me/{who}?text={urllib.parse.quote(text)}"


class OwnAccountSender:
    """Used only when the owner has signed their own Telegram account in (./start.sh login).
    The single door to that account: send() runs only after the owner taps Send on that exact text,
    and replies are read only from people an approved invite went to. Nothing else is read."""
    def __init__(self, user):
        self.user, self.watching = user, {}  # telegram user id -> contact name

    async def send(self, contact, text):
        handle = (contact.get("telegram") or os.environ.get("DEMO_FRIEND_TELEGRAM") or "").strip()
        if not handle:
            raise RuntimeError(f"no Telegram handle for {contact['name']}")
        who = await self.user.get_entity(handle)
        await self.user.send_message(who, text, link_preview=False)
        self.watching.setdefault(who.id, set()).add(contact["name"])  # in a demo one teammate may play several friends


class AndroidSmsSender:
    """Used when SEND_MODE=android. The approved text goes out as a normal SMS from the owner's own Android
    phone and SIM, through the httpSMS app installed on that phone (https://httpsms.com).
    Same two doors as the Telegram account: send() runs only after the owner taps Send on that exact text,
    and replies() looks only at the threads with people an approved invite went to."""
    label = "your own number, as a text"
    API = os.environ.get("HTTPSMS_API", "https://api.httpsms.com/v1")

    def __init__(self):
        self.me = os.environ["HTTPSMS_FROM"].strip()
        self.http = httpx.AsyncClient(timeout=30, headers={"x-api-Key": os.environ["HTTPSMS_API_KEY"]})
        self.watching = {}  # friend's number -> {"name", "seen": ids of texts already handled}

    async def _thread(self, number):
        r = await self.http.get(f"{self.API}/messages", params={"owner": self.me, "contact": number, "limit": 20})
        r.raise_for_status()
        return r.json().get("data") or []

    async def send(self, contact, text):
        to = (contact.get("phone") or os.environ.get("DEMO_FRIEND_PHONE") or "").strip()
        if not to:
            raise RuntimeError(f"no phone number for {contact['name']}")
        first_time = to not in self.watching
        w = self.watching.setdefault(to, {"name": contact["name"], "seen": set()})
        w["name"] = contact["name"]
        if first_time:  # texts already in the thread are history, not an answer to this invite
            w["seen"].update(m["id"] for m in await self._thread(to))
        r = await self.http.post(f"{self.API}/messages/send", json={"content": text, "from": self.me, "to": to})
        if r.status_code >= 300:
            raise RuntimeError(f"the SMS gateway answered {r.status_code}: {r.text[:150]}")

    async def replies(self):
        """New texts from invited numbers only: [(contact name, text)], oldest first."""
        out = []
        for number, w in self.watching.items():
            fresh = [m for m in await self._thread(number) if m["id"] not in w["seen"]]
            w["seen"].update(m["id"] for m in fresh)
            fresh.sort(key=lambda m: m.get("order_timestamp") or m.get("created_at") or "")
            out += [(w["name"], m.get("content", "")) for m in fresh if m.get("type") == "mobile-originated"]
        return out


async def own_account():
    """The owner's signed-in account, or None (then we fall back to tap-to-send links)."""
    api_id, api_hash = os.environ.get("TELEGRAM_API_ID"), os.environ.get("TELEGRAM_API_HASH")
    if not (api_id and api_hash and (ROOT / ".secrets" / "tg_user.session").exists()) or os.environ.get("SEND_MODE") == "link":
        return None
    from telethon import TelegramClient
    user = TelegramClient(str(ROOT / ".secrets" / "tg_user"), int(api_id), api_hash)
    await user.connect()
    if not await user.is_user_authorized():
        await user.disconnect()
        return None
    return user


async def hear(bot, file_id):
    """Turn the owner's voice message into text (speech-to-text on this side; the brain only ever sees the text)."""
    from openai import OpenAI
    info = await bot.call("getFile", file_id=file_id)
    url = API.replace("/bot", "/file/bot", 1) + "/" + info["file_path"]
    audio = (await bot.http.get(url)).content
    def run():
        return OpenAI().audio.transcriptions.create(model=os.environ.get("VOICE_MODEL", "whisper-1"),
                                                    file=("voice.ogg", audio)).text.strip()
    return await asyncio.to_thread(run)


async def claim_owner(bot, me):
    """The bot answers one person. First run: whoever opens the one-time link printed here becomes the owner."""
    if OWNER_FILE.exists():
        return json.loads(OWNER_FILE.read_text())
    code = secrets.token_urlsafe(8)
    link = f"https://t.me/{me['username']}?start={code}"
    (ROOT / ".run").mkdir(exist_ok=True)
    (ROOT / ".run" / "claim_link.txt").write_text(link + "\n")
    print(f"\nOpen this link in Telegram and press Start (one time):\n  {link}\n", flush=True)
    offset = 0
    while True:
        for u in await bot.call("getUpdates", offset=offset, timeout=25, allowed_updates=["message"]):
            offset = u["update_id"] + 1
            m = u.get("message") or {}
            if m.get("text", "").strip() == f"/start {code}":
                owner = {"id": m["from"]["id"], "first_name": m["from"].get("first_name", "there"), "offset": offset}
                OWNER_FILE.write_text(json.dumps(owner))
                OWNER_FILE.chmod(0o600)
                return owner


async def main():
    bot = Bot()
    me = await bot.call("getMe")
    owner = await claim_owner(bot, me)
    print(f"owner: {owner['first_name']}. starting the smol machine...", flush=True)
    brain = await asyncio.to_thread(Brain(owner=owner["first_name"]).start)
    print("machine check:", brain.probe(), flush=True)
    ui = BotUI(bot, owner["id"])
    android = os.environ.get("SEND_MODE") == "android" and os.environ.get("HTTPSMS_API_KEY") and os.environ.get("HTTPSMS_FROM")
    user = None if android else await own_account()
    account = await user.get_me() if user else None
    # The bot answers its owner only. The account you signed in with ./start.sh login is provably yours too,
    # so it may also talk to the bot; replies go to whichever of your accounts wrote last.
    owners = {owner["id"]} | ({account.id} if account else set())
    sender = AndroidSmsSender() if android else OwnAccountSender(user) if user else HandOff()
    flow = Flow(brain, ui, sender, mail, owner["first_name"])
    busy = asyncio.Lock()

    async def step(coro):
        async with busy:
            try:
                await coro
            except Exception as e:
                await ui.say(f"Something went wrong on my side ({type(e).__name__}: {str(e)[:200]}). Nothing was sent.")

    seen = set()

    async def check_mail(force=False):
        if not mail.connected():
            if force:
                await ui.say("Gmail isn't connected yet, so I can't see confirmation emails. Send me the event link instead.")
            return
        try:
            found = await asyncio.to_thread(mail.find_confirmations)
        except Exception as e:  # a failed check is retried on the next round, not reported every 30 seconds
            print("mail check failed:", type(e).__name__, str(e)[:140], flush=True)
            if force:
                await ui.say("I couldn't reach Gmail just now. Try again in a moment.")
            return
        fresh = [m for m in found if m["id"] not in seen and not REMINDER.search(m["subject"])]  # a reminder is not a new signup
        seen.update(m["id"] for m in found)
        if not force:
            print(time.strftime("mail check %H:%M:%S:"), len(found), "event emails in the last 2 days,", len(fresh), "new", flush=True)
        target = fresh[0] if fresh else (found[0] if force and found else None)
        if target:
            await flow.on_signup(email={k: target[k] for k in ("from", "subject", "date", "text")}, asked=force)
        elif force:
            await ui.say("No event confirmation in your inbox from the last two days.")

    seen_plans = set()

    async def check_calendar():
        """A new thing the owner put on their own Google Calendar is a trigger too (no email needed)."""
        if not (mail.connected() and mail.calendar_connected()) or flow.stage != "idle":
            return  # never interrupt a run in progress; the plan stays unseen and is picked up afterwards
        try:
            plans = await asyncio.to_thread(mail.upcoming_own_plans)
        except Exception as e:
            return print("calendar check failed:", type(e).__name__, str(e)[:140], flush=True)
        fresh = [p for p in plans if p["id"] not in seen_plans]
        seen_plans.update(p["id"] for p in plans)
        if fresh:
            print(time.strftime("calendar check %H:%M:%S:"), len(fresh), "new plan(s) on the calendar", flush=True)
            await flow.on_calendar_plan(fresh[0])

    async def mail_loop():
        if mail.connected():
            seen.update(m["id"] for m in await asyncio.to_thread(mail.find_confirmations))  # old mail is not news
            if mail.calendar_connected():
                try:
                    seen_plans.update(p["id"] for p in await asyncio.to_thread(mail.upcoming_own_plans))  # nor are old plans
                except Exception as e:
                    print("calendar baseline failed:", type(e).__name__, str(e)[:140], flush=True)
        while True:
            await asyncio.sleep(POLL_SECONDS)
            await step(check_mail())
            await step(check_calendar())

    async def telegram_loop():
        offset = owner.get("offset", 0)
        while True:
            try:
                updates = await bot.call("getUpdates", offset=offset, timeout=25,
                                         allowed_updates=["message", "callback_query"])
            except Exception as e:
                print("telegram poll error:", str(e)[:120], flush=True)
                await asyncio.sleep(3)
                continue
            for u in updates:
                offset = u["update_id"] + 1
                if cq := u.get("callback_query"):
                    try:
                        await bot.call("answerCallbackQuery", callback_query_id=cq["id"])
                    except Exception:
                        continue  # a tap from before a restart: too old to act on
                    if cq["from"]["id"] in owners:
                        ui.chat_id = cq["from"]["id"]
                        asyncio.create_task(step(flow.on_button(cq["data"])))
                    continue
                m = u.get("message") or {}
                if m.get("from", {}).get("id") not in owners:
                    continue  # the bot answers its owner only
                ui.chat_id = m["from"]["id"]
                text = (m.get("text") or m.get("caption") or "").strip()
                if not text and (m.get("voice") or m.get("audio")):
                    try:
                        text = await hear(bot, (m.get("voice") or m.get("audio"))["file_id"])
                        await ui.say(f"I heard: \"{text}\"")
                    except Exception as e:
                        await ui.say(f"I couldn't make out that voice message ({type(e).__name__}). Try again or type it.")
                        continue
                if not text:
                    continue
                if text.startswith("/start"):
                    asyncio.create_task(step(ui.say("I'm watching for event confirmations. Sign up for something, send me an event link, or say \"check my email\".")))
                elif text == "/check" or (CHECK_WORDS.search(text) and not m.get("forward_origin")
                                          and (flow.stage == "idle" or (flow.stage == "out" and not flow.handoff))):
                    asyncio.create_task(step(check_mail(force=True)))
                else:
                    origin = m.get("forward_origin") or {}
                    hint = (origin.get("sender_user") or {}).get("first_name") or origin.get("sender_user_name")
                    asyncio.create_task(step(flow.on_text(text, hint=hint)))

    jobs = [mail_loop(), telegram_loop()]
    mode = "tap-to-send links (no access to your Telegram account)"
    if android:
        async def sms_loop():
            while True:
                await asyncio.sleep(5)
                try:
                    for name, text in await sender.replies():
                        await step(flow.on_friend_message([name], text))
                except Exception as e:
                    print("sms poll error:", str(e)[:120], flush=True)

        jobs.append(sms_loop())
        mode = "texts from your own Android number, only after you tap Send"
    if user:
        from telethon import events

        async def friend_reply(ev):
            names = sender.watching.get(ev.sender_id)
            if names and ev.is_private and ev.raw_text:  # every other chat in the account is ignored, unread
                await step(flow.on_friend_message(list(names), ev.raw_text))

        user.add_event_handler(friend_reply, events.NewMessage(incoming=True))
        if account.id != owner["id"]:  # a bot may not write first: open this account's thread with it
            await user.send_message(me["username"], "/start")
        jobs.append(user.run_until_disconnected())
        mode = f"sending from your account ({account.first_name}) only after you tap Send"
    await ui.say(f"Sidekick is on, {owner['first_name']}. Sign up for an event and I'll notice the confirmation email, "
                 "send me an event link, or say \"check my email\".")
    print(f"Sidekick is live as @{me['username']}. Mode: {mode}. Ctrl-C to stop.", flush=True)
    try:
        await asyncio.gather(*jobs)
    finally:
        await asyncio.to_thread(brain.stop)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
