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

    # Klik tab Gold labels - wait for the button to be enabled/visible
    gold_tab = page.get_by_role("button", name="Gold labels")
    gold_tab.wait_for(state="visible", timeout=15000)
    gold_tab.click()
    page.wait_for_timeout(2000)

    body = page.locator("body").inner_text()
    print("GOLD TAB TEXT (first 1500):", body[:1500])

    # Cek apakah tampil "No gold labels yet"
    empty = page.get_by_text("No gold labels yet")
    print("NO GOLD LABELS VISIBLE:", empty.is_visible() if empty.count() else "N/A")

    # Ambil jumlah label dari navigasi
    n_labels_text = page.locator(".nav-link.selected span").nth(1).inner_text()
    print("Gold labels count:", n_labels_text)

    page.screenshot(path=SHOT, full_page=True)

    # Parse count
    n = int(n_labels_text.replace(",", "")) if "," in n_labels_text else int(n_labels_text)
    print(f"Gold labels: {n}")

    assert n >= 1, "Harus ada minimal 1 gold label setelah POST /api/gold-labels"
    browser.close()
    print("OK: Gold labels tab tampil dengan data setelah POST /api/gold-labels")
