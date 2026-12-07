from playwright.sync_api import sync_playwright, expect

URL = "http://127.0.0.1:5174"
SHOT = r"C:\Users\User\AppData\Local\Temp\opencode\gold_labels_dashboard.png"

with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    page = browser.new_page(viewport={"width": 1500, "height": 1000})
    page.on("dialog", lambda dialog: dialog.accept())
    page.on("console", lambda msg: print("CONSOLE:", msg.type, msg.text) if msg.type == "error" else None)

    page.goto(URL, wait_until="domcontentloaded")
    page.wait_for_timeout(2000)
    page.locator(".nav-link", has_text="Review queue").click()

    # Tunggu antrean REVIEW termuat
    page.locator(".pair-list-row .pair-item").first.wait_for(state="visible", timeout=120000)
    page.locator(".pair-list-row .pair-item").first.click()
    page.get_by_text("Human decision").wait_for(state="visible", timeout=60000)

    page.locator(".decision-panel .reviewer-fields input").nth(0).fill("dashboard-test")
    page.locator(".decision-panel .reviewer-fields input").nth(1).fill("Uji fitur gold label dari dashboard")
    page.locator(".decision-panel select").select_option("eval")

    page.get_by_role("button", name="Confirm match").click()
    page.wait_for_timeout(8000)

    body_after_save = page.locator("body").inner_text()
    print("SAVE FEEDBACK PRESENT:", "Gold label split: eval" in body_after_save)

    # Buka tab gold label
    page.get_by_role("button", name="Gold labels").click()
    page.locator(".pair-list-card .pair-item").first.wait_for(state="visible", timeout=60000)
    page.wait_for_timeout(1500)
    body = page.locator(".review-list-card").inner_text()
    print("GOLD TAB TEXT:\n", body[:1500])
    page.screenshot(path=SHOT, full_page=True)

    assert "Holdout (eval)" in body, "Baris gold label dengan split eval tidak muncul"
    assert "dashboard-test" in body, "Reviewer tidak muncul di gold label"
    assert "Uji fitur gold label dari dashboard" in body, "Alasan tidak muncul"
    print("OK: gold label tampil di dashboard")

    browser.close()
