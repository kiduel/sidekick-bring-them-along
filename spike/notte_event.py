"""Spike: can Notte read a real event page, and is the guest list visible?"""
import os, re, sys, json
from notte_sdk import NotteClient

client = NotteClient()
url = sys.argv[1] if len(sys.argv) > 1 else "https://lu.ma/sf"
with client.Session() as s:
    s.execute(type="goto", url=url)
    md = s.scrape()
    md = md if isinstance(md, str) else getattr(md, "markdown", str(md))
    print("SESSION", s.session_id)
    print("LEN", len(md))
    print(md[:int(os.environ.get("N", "3500"))])
    links = sorted(set(re.findall(r"\((https://(?:lu\.ma|luma\.com)/[a-z0-9-]{6,})\)", md)))
    print("EVENT LINKS", json.dumps(links[:15]))
