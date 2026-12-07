from playwright.sync_api import sync_playwright, expect

URL = "http://127.0.0.1:5174"

with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    page = browser.new_page(viewport={"width": 1500, "height": 1000})
    page.on("dialog", lambda dialog: dialog.accept())
    page.on("console", lambda msg: print("CONSOLE:", msg.type, msg.text) if msg.type == "error" else None)

    page.goto(URL, wait_until="domcontentloaded")
    page.wait_for_timeout(2000)

    # Cek struktur navigasi - ambil semua button dengan role button di header
    header_buttons = page.locator(".nav-link")
    print("Total .nav-link:", header_buttons.count())

    # Cek titles dan inner text
    for i in range(header_buttons.count()):
        btn = header_buttons.nth(i)
        title = btn.get_attribute("title") or ""
        try:
            text = btn.inner_text(timeout=3000)
        except:
            text = "(timeout)"
        print(f"  [{i}] title={title!r} text={text!r}")

    # Coba cari button berdasarkan text langsung
    for name in ["Review queue", "Gold labels", "Analytics", "Dashboard"]:
        try:
            btn = page.get_by_role("button", name=name)
            print(f"Found '{name}': visible={btn.is_visible()}, enabled={btn.is_enabled()}")
        except Exception as e:
            print(f"'{name}' NOT found: {e}")

    browser.close()
