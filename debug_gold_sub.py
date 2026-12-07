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

    # Selari di dalam review card, cari tombol Gold labels sub-tab
    # Dari App.jsx line 2269: <button className={reviewTab==='gold'?'selected':''} onClick={()=>setReviewTab('gold')}>Gold labels
    # Cari di dalam card review-detail
    gold_sub = page.get_by_role("button", name="Gold labels")
    print("Gold sub btn visible:", gold_sub.is_visible(timeout=5000))
    if gold_sub.is_visible():
        gold_sub.click()
        page.wait_for_timeout(2000)

        body = page.locator("body").inner_text()
        print("GOLD SUB TAB TEXT:", body[:1500])

        # Cek count
        count_text = page.locator(".nav-link.selected span").nth(1).inner_text()
        print("Gold count:", count_text)

    browser.close()
