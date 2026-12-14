"""Gmail access for the agent via Google OAuth (Gmail API).

Setup (once):
  1. Put the OAuth "Desktop app" client file at sidekick/.secrets/gmail_client.json
  2. python gmail_client.py login      -> opens a browser, you sign in, token is saved
Then:
  python gmail_client.py find          -> newest event-confirmation emails (subject/from only)

Scopes are the narrowest that do the job: read mail, send mail. No delete, no settings.
"""
import base64
import os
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
    "https://www.googleapis.com/auth/calendar.events",  # create the event on your calendar and invite the friend
]
# What counts as "I just signed up for an event".
CONFIRM_QUERY = 'newer_than:2d (from:lu.ma OR from:luma-mail.com OR from:eventbrite.com OR from:partiful.com OR subject:"registration confirmed" OR subject:"you\'re in" OR subject:"you are registered")'


def login():
    flow = InstalledAppFlow.from_client_secrets_file(str(CLIENT), SCOPES)
    # GMAIL_NO_BROWSER=1: print the sign-in address instead of opening the default browser
    creds = flow.run_local_server(port=0, open_browser=not os.environ.get("GMAIL_NO_BROWSER"),
                                  authorization_prompt_message="SIGNIN_URL {url}", timeout_seconds=900)
    TOKEN.write_text(creds.to_json())
    TOKEN.chmod(0o600)
    return creds


def _creds():
    creds = Credentials.from_authorized_user_file(str(TOKEN))  # scopes are whatever was granted at sign-in
    if not creds.valid and creds.refresh_token:
        creds.refresh(Request())
        TOKEN.write_text(creds.to_json())
    return creds


def service():
    return build("gmail", "v1", credentials=_creds(), cache_discovery=False)


def calendar_connected():
    import json
    return TOKEN.exists() and any("calendar" in s for s in json.loads(TOKEN.read_text()).get("scopes", []))


def create_calendar_event(event, attendee_emails, note=""):
    """Put the event on the owner's own Google Calendar and add the friend as a guest.
    Google itself emails the guest a normal calendar invitation (sendUpdates=all)."""
    cal = build("calendar", "v3", credentials=_creds(), cache_discovery=False)
    body = {
        "summary": event["name"],
        "location": event.get("where") or "",
        "description": "\n\n".join(x for x in (note, ("Event page: " + event["url"]) if event.get("url") else "") if x),
        "start": {"dateTime": event["start_iso"]},
        "end": {"dateTime": event["end_iso"]},
        "attendees": [{"email": e} for e in attendee_emails],
        "extendedProperties": {"private": {"sidekick": "1"}},  # so the agent never mistakes its own event for a new plan
    }
    made = cal.events().insert(calendarId="primary", body=body, sendUpdates="all").execute()
    return {"id": made["id"], "link": made.get("htmlLink")}


def upcoming_own_plans(days=21):
    """Things the owner put on their own calendar themselves: upcoming, not recurring, no guests yet, not made by the agent."""
    import datetime as dt
    cal = build("calendar", "v3", credentials=_creds(), cache_discovery=False)
    now = dt.datetime.now(dt.timezone.utc)
    items = cal.events().list(calendarId="primary", timeMin=now.isoformat(), timeMax=(now + dt.timedelta(days=days)).isoformat(),
                              singleEvents=True, orderBy="startTime", maxResults=50).execute().get("items", [])
    out = []
    for e in items:
        if (e.get("status") == "cancelled" or e.get("recurringEventId") or e.get("attendees")
                or not (e.get("creator") or {}).get("self")
                or (e.get("extendedProperties") or {}).get("private", {}).get("sidekick")
                or e.get("eventType", "default") != "default" or not e.get("summary")):
            continue
        all_day = "date" in e["start"]
        start = e["start"].get("dateTime") or e["start"]["date"] + "T09:00:00"
        end = e["end"].get("dateTime") or e["start"]["date"] + "T17:00:00"
        out.append({"id": e["id"], "name": e["summary"], "where": e.get("location") or "", "notes": e.get("description") or "",
                    "start_iso": start, "end_iso": end, "all_day": all_day, "created": e.get("created", "")})
    return out


def add_calendar_guests(event_id, emails):
    """Add more guests to an event the agent created; Google emails only the new ones."""
    cal = build("calendar", "v3", credentials=_creds(), cache_discovery=False)
    ev = cal.events().get(calendarId="primary", eventId=event_id).execute()
    have = {a["email"].lower() for a in ev.get("attendees", [])}
    new = [e for e in emails if e.lower() not in have]
    if new:
        cal.events().patch(calendarId="primary", eventId=event_id, sendUpdates="all",
                           body={"attendees": ev.get("attendees", []) + [{"email": e} for e in new]}).execute()
    return new


def delete_calendar_event(event_id):
    build("calendar", "v3", credentials=_creds(), cache_discovery=False).events().delete(
        calendarId="primary", eventId=event_id, sendUpdates="none").execute()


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


def my_address():
    return service().users().getProfile(userId="me").execute()["emailAddress"]


def build_message(to, subject, body, ics_text=None):
    """An email that calendar apps show as an invitation (with an .ics copy attached)."""
    msg = EmailMessage()
    msg["To"] = ", ".join(to) if isinstance(to, (list, tuple)) else to
    msg["Subject"] = subject
    msg.set_content(body)
    if ics_text:
        msg.add_alternative(ics_text, subtype="calendar", params={"method": "REQUEST"})
        msg.add_attachment(ics_text.encode(), maintype="application", subtype="ics", filename="invite.ics")
    return msg


def send_invite(to, subject, body, ics_text=None):
    """Send an email as the user, optionally as a calendar invitation."""
    raw = base64.urlsafe_b64encode(build_message(to, subject, body, ics_text).as_bytes()).decode()
    return service().users().messages().send(userId="me", body={"raw": raw}).execute()


def connected():
    return TOKEN.exists()


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "find"
    if cmd == "login":
        login()
        print("signed in; token saved")
    else:
        for e in find_confirmations():
            print(e["date"], "|", e["from"], "|", e["subject"])
