"""Run with python -m tests.browser_refresh on a machine with Chrome and Playwright."""
import json
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.sync_api import sync_playwright, expect

from poe2_quant.static_export import export_static_site
from tests.test_advisor_and_rounds import _seed_market


def run(folder):
    db = folder / "market.sqlite3"
    _seed_market(db, n_hours=14)
    export_static_site(out_dir=folder, db_path=db)
    snap = json.loads((folder / "data/market_snapshot.json").read_text(encoding="utf-8"))
    now = int(time.time())
    hour = (now // 3600 - 1) * 3600
    snap["range"]["max_hour_ts"] = hour
    snap["generated_at"] = now - 10
    snap["rates_e"]["divine"] = 300
    for band in snap["bands_12"].values():
        band.update(sell_lo=100, sell_hi=101, last_trade_hour=hour)
    calls = []
    errors = []

    def serve(route):
        name = route.request.url.split("?")[0].split("/")[-1]
        if name == "market_snapshot.json":
            calls.append("snapshot")
            route.fulfill(json=snap)
        elif name == "version.json":
            calls.append("version")
            route.fulfill(json=snap["generated_at"])
        elif name in {"index.html", "engine.js", "app.js", "currencies.js", "styles.css"}:
            route.fulfill(path=folder / name)
        else:
            route.abort()

    with sync_playwright() as driver:
        browser = driver.chromium.launch(channel="chrome", headless=True)
        page = browser.new_page()
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.route("**/*", serve)
        page.clock.install()
        page.goto("https://test.github.io/index.html")
        expect(page.locator("#rates-text")).to_contain_text("300 E")
        page.fill("#start-e", "300")
        page.click("#btn-start-round")
        expect(page.locator("[data-pay=E]")).to_have_attribute("aria-pressed", "true")
        page.click("[data-pay=D]")
        expect(page.locator("#recs-list")).to_contain_text("余额为零")
        page.click("[data-pay=E]")
        page.click("[data-sort='2']")
        first = page.locator("article.idea").first
        arrow = first.locator(".compare-arrow")
        gain = first.locator(".compare .pnl-pos")
        for expanded in (True, False):
            gain.click()
            expect(gain).to_have_css("transform", "none")
            expect(arrow).to_have_css("transform", "matrix(-1, 0, 0, -1, 0, 0)" if expanded else "none")
        page.locator(".idea .compare").first.click(timeout=5000)
        expect(page.locator(".expanded .market-table button")).to_have_count(3)
        page.fill(".expanded .lot-form input", "2")
        page.click(".expanded .lot-form button:not(.reset-size)")
        expect(page.locator(".expanded .compare").first).to_contain_text("2 个")
        page.click(".expanded .reset-size")
        page.click(".expanded [data-place-idx]", timeout=5000)
        page.click("[data-pay=C]")
        order = page.locator("#active-orders-list .asset strong").first
        original = order.inner_text()
        page.clock.fast_forward(31000)
        page.wait_for_function("document.querySelector('#sync-text').title.includes('页面检查')")
        expect(page.locator("#active-orders-list .warning")).to_have_count(0)
        snap["generated_at"] += 1
        snap["rates_e"]["divine"] = 310
        snap["publication"] = dict(generated_at=now, trigger="schedule")
        page.clock.fast_forward(31000)
        expect(page.locator("#rates-text")).to_contain_text("310 E")
        assert "定时自动更新" in page.locator("#sync-text").get_attribute("title")
        expect(order).to_have_text(original)
        assert calls.count("snapshot") == 2 and calls.count("version") >= 2, calls
        snap["generated_at"] += 1
        snap["rates_e"]["divine"] = 320
        page.evaluate("window.dispatchEvent(new Event('focus'))")
        expect(page.locator("#rates-text")).to_contain_text("320 E")
        snap["range"]["max_hour_ts"] -= 3600
        snap["generated_at"] += 1
        page.evaluate("window.dispatchEvent(new Event('online'))")
        expect(page.locator("#sync-text")).to_contain_text("刷新失败")
        expect(page.locator("#rates-text")).to_contain_text("320 E")
        expect(order).to_have_text(original)
        page.clock.fast_forward(10800000)
        expect(page.locator("#sync-text")).to_contain_text("过期")
        expect(page.locator("[data-place-idx]")).to_have_count(0)
        expect(page.locator("[data-act=cancel]")).to_be_enabled()
        assert not errors, errors
        browser.close()


if __name__ == "__main__":
    with TemporaryDirectory() as path:
        run(Path(path))
    print("Browser refresh checks passed")
