from playwright.sync_api import sync_playwright

URL = "http://127.0.0.1:5174"
with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    page = browser.new_page(viewport={"width": 1500, "height": 1000})
    page.on("dialog", lambda dialog: dialog.accept())
    page.on("console", lambda msg: print("CONSOLE:", msg.type, msg.text))
    page.on("response", lambda res: print("RESP:", res.status, res.url) if "/api/pairs" in res.url else None)
    page.goto(URL, wait_until="domcontentloaded")
    page.wait_for_timeout(1500)
    page.locator(".nav-link", has_text="Review queue").click()
    page.wait_for_timeout(25000)
    rows = page.locator(".pair-list-row")
    print("ROW COUNT:", rows.count())
    print("PAIR ITEM COUNT:", page.locator(".pair-item").count())
    print("EMPTY TEXT:", page.locator(".empty-state").all_inner_texts())
    body = page.locator("body").inner_text().encode("ascii", "ignore").decode()
    with open(r"C:\Users\User\AppData\Local\Temp\opencode\debug_body.txt", "w", encoding="utf-8") as fh:
        fh.write(page.locator("body").inner_text())
    print("BODY SNIPPET:", body[:1200])
    page.screenshot(path=r"C:\Users\User\AppData\Local\Temp\opencode\debug_review.png", full_page=True)
    browser.close()
