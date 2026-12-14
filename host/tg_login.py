"""One-time: sign your own Telegram account in on this machine.

Run it yourself in a terminal; it asks for the code Telegram sends you (and your two-step password
if you have one). The number comes from TELEGRAM_PHONE in .env, or it asks for it.
The session is saved to .secrets/ (git-ignored).
"""
import os
import pathlib

from telethon.sync import TelegramClient

SECRETS = pathlib.Path(__file__).resolve().parent.parent / ".secrets"
SECRETS.mkdir(exist_ok=True)
c = TelegramClient(str(SECRETS / "tg_user"), int(os.environ["TELEGRAM_API_ID"]), os.environ["TELEGRAM_API_HASH"])
phone = os.environ.get("TELEGRAM_PHONE", "").strip()
c.start(phone=phone) if phone else c.start()
me = c.get_me()
print(f"Signed in as {me.first_name}. You can close this.")
c.disconnect()
