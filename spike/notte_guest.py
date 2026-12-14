"""Spike: open a real Luma event in Notte over CDP; what attendee info is public?"""
import re, sys, json
from notte_sdk import NotteClient
from playwright.sync_api import sync_playwright

client = NotteClient()
with client.Session() as s:
    with sync_playwright() as p:
        b = p.chromium.connect_over_cdp(s.cdp_url())
        page = b.contexts[0].pages[0]
        url = sys.argv[1] if len(sys.argv) > 1 else None
        if not url:
            page.goto("https://lu.ma/sf", wait_until="domcontentloaded"); page.wait_for_timeout(3000)
            hrefs = page.eval_on_selector_all("a[href]", "els => els.map(e => e.getAttribute('href'))")
            ev = [h for h in hrefs if re.fullmatch(r"/[a-z0-9]{8}", h or "")]
            print("event hrefs:", ev[:8])
            url = "https://lu.ma" + ev[0]
        page.goto(url, wait_until="domcontentloaded"); page.wait_for_timeout(4000)
        print("URL", page.url, "| TITLE", page.title())
        text = page.inner_text("body")
        i = max(text.find("Going"), 0)
        print("--- around 'Going':", repr(text[max(0, i-300): i+400]))
        for kw in ("Register", "Request to Join", "One-Click", "Sign in", "Guests", "Going", "others"):
            print(kw, "->", kw in text)
        ld = page.eval_on_selector_all('script[type="application/ld+json"]', "els => els.map(e => e.textContent)")
        for x in ld[:1]:
            d = json.loads(x); print("JSON-LD:", {k: (str(d.get(k))[:120]) for k in ("name", "startDate", "endDate", "location")})
        b.close()
    print("recording/session id:", s.session_id)
