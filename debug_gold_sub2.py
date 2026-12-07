from playwright.sync_api import sync_playwright, expect

URL = "http://127.0.0.1:5174"

with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    page = browser.new_page(viewport={"width": 1500, "height": 1000})
    page.on("dialog", lambda dialog: dialog.accept())
    page.on("console", lambda msg: print("CONSOLE:", msg.type, msg.text) if msg.type == "error" else None)

    page.goto(URL, wait_until="domcontentloaded")
    page.wait_for_timeout(2000)

    # Klik Review queue dari top nav
    review_top = page.get_by_role("button", name="Review queue")
    review_top.click()
    page.wait_for_timeout(3000)

    # Cari tombol Gold labels sub-tab di dalam review card
    gold_sub = page.get_by_role("button", name="Gold labels")
    gold_sub.click()
    page.wait_for_timeout(2000)

    # Ambil teks body dan simpan ke file
    body = page.locator("body")
    body_text = body.inner_text()
    # Handle unicode properly
    body_text_utf8 = body_text.encode("utf-8", errors="replace").decode("utf-8", errors="replace")
    with open(r"C:\Users\User\AppData\Local\Temp\opencode\gold_body.txt", "w", encoding="utf-8") as f:
        f.write(body_text_utf8)
    print("Body length:", len(body_text_utf8))
    print("Body snippet (first 500):", body_text_utf8[:500])

    # Cek count dari navigasi
    try:
        count_text = page.locator(".nav-link.selected span").nth(1).inner_text()
        print("Gold count:", count_text)
    except Exception as e:
        print("Count error:", e)

    # Ambil screenshot
    page.screenshot(path=r"C:\Users\User\AppData\Local\Temp\opencode\gold_labels_dashboard.png", full_page=True)

    browser.close()
    print("OK: Gold sub-tab accessed and body saved")
