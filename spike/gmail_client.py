"""Gmail access for the agent via Google OAuth (Gmail API).

Setup (once):
  1. Put the OAuth "Desktop app" client file at sidekick/.secrets/gmail_client.json
  2. python gmail_client.py login      -> opens a browser, you sign in, token is saved
Then:
  python gmail_client.py find          -> newest event-confirmation emails (subject/from only)

Scopes are the narrowest that do the job: read mail, send mail. No delete, no settings.
"""
import base64
import sys
from email.message import EmailMessage
from pathlib import Path

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

SECRETS = Path(__file__).resolve().parent.parent / ".secrets"
CLIENT = SECRETS / "gmail_client.json"
TOKEN = SECRETS / "gmail_token.json"
SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.send",
]
# What counts as "I just signed up for an event".
CONFIRM_QUERY = 'newer_than:2d (from:lu.ma OR from:luma-mail.com OR from:eventbrite.com OR subject:"registration confirmed" OR subject:"you\'re in" OR subject:"you are registered")'


def login():
    flow = InstalledAppFlow.from_client_secrets_file(str(CLIENT), SCOPES)
    creds = flow.run_local_server(port=0)
    TOKEN.write_text(creds.to_json())
    TOKEN.chmod(0o600)
    return creds


def service():
    creds = Credentials.from_authorized_user_file(str(TOKEN), SCOPES)
    if not creds.valid and creds.refresh_token:
        creds.refresh(Request())
        TOKEN.write_text(creds.to_json())
    return build("gmail", "v1", credentials=creds, cache_discovery=False)


def _body_text(payload):
    if payload.get("mimeType", "").startswith("text/plain") and payload.get("body", {}).get("data"):
        return base64.urlsafe_b64decode(payload["body"]["data"]).decode("utf-8", "replace")
    for part in payload.get("parts", []) or []:
        text = _body_text(part)
        if text:
            return text
    return ""


def find_confirmations(query=CONFIRM_QUERY, limit=5):
    svc = service()
    ids = svc.users().messages().list(userId="me", q=query, maxResults=limit).execute().get("messages", [])
    out = []
    for m in ids:
        msg = svc.users().messages().get(userId="me", id=m["id"], format="full").execute()
        headers = {h["name"].lower(): h["value"] for h in msg["payload"]["headers"]}
        out.append({
            "id": m["id"],
            "from": headers.get("from", ""),
            "subject": headers.get("subject", ""),
            "date": headers.get("date", ""),
            "text": _body_text(msg["payload"])[:6000] or msg.get("snippet", ""),
        })
    return out


def send_invite(to, subject, body, ics_text=None):
    """Send an email as the user, optionally with a calendar invite attached."""
    msg = EmailMessage()
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(body)
    if ics_text:
        msg.add_attachment(ics_text.encode(), maintype="text", subtype="calendar",
                           filename="invite.ics", params={"method": "REQUEST"})
    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
    return service().users().messages().send(userId="me", body={"raw": raw}).execute()


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "find"
    if cmd == "login":
        login()
        print("signed in; token saved")
    else:
        for e in find_confirmations():
            print(e["date"], "|", e["from"], "|", e["subject"])
