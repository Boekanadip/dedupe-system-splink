from playwright.sync_api import sync_playwright

URL = "http://127.0.0.1:5174"
with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    page = browser.new_page(viewport={"width": 1500, "height": 1200})
    page.on("dialog", lambda dialog: dialog.accept())
    page.goto(URL, wait_until="domcontentloaded")
    page.wait_for_timeout(1500)
    page.locator(".nav-link", has_text="Review queue").click()
    page.locator(".pair-list-row .pair-item").first.wait_for(state="visible", timeout=120000)
    page.locator(".pair-list-row .pair-item").first.click()
    page.get_by_text("Human decision").wait_for(state="visible", timeout=60000)
    page.wait_for_timeout(3000)
    print("decision-panel count:", page.locator(".decision-panel").count())
    print("reviewer-fields count:", page.locator(".reviewer-fields").count())
    print("decision panel html:", page.locator(".decision-panel").inner_html()[:3000] if page.locator(".decision-panel").count() else "NONE")
    browser.close()
