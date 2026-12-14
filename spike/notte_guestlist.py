import sys
from notte_sdk import NotteClient
from playwright.sync_api import sync_playwright
client = NotteClient()
with client.Session() as s:
    with sync_playwright() as p:
        b = p.chromium.connect_over_cdp(s.cdp_url())
        page = b.contexts[0].pages[0]
        page.goto(sys.argv[1], wait_until="domcontentloaded"); page.wait_for_timeout(4000)
        before = page.inner_text("body")
        page.get_by_text("others", exact=False).first.click(); page.wait_for_timeout(3000)
        after = page.inner_text("body")
        new = [l for l in after.split("\n") if l.strip() and l not in before]
        print("NEW TEXT AFTER CLICK:", new[:40])
        b.close()
