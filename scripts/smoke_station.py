"""Browser acceptance for the loopback-only station view. Uses synthetic data exclusively."""
import asyncio
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import station
from playwright.async_api import async_playwright, expect
from aiohttp import web


async def exercise(browser, output):
    p = station.example()
    p.labels["Q16.0"] = '<img src=x onerror="window.injected=1">'
    sig = station.Signals(p, lambda _: None)
    source = [sig]
    view = station.StationView(p, lambda: (source[0], None), demo=True)
    app = web.Application(middlewares=[station.private])
    view.mount(app)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    job = asyncio.create_task(station.playback(sig))
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        view.authority = "127.0.0.1:" + str(runner.addresses[0][1])
        url = "http://" + view.authority + "/station"
        tab = await browser.new_page(viewport={"width": 1440, "height": 970})
        tab.set_default_timeout(5500)
        errors, log = [], []
        tab.on("pageerror", lambda error: errors.append(str(error)))
        tab.on("request", lambda req: log.append((req.method, req.url)))
        await tab.goto(url + "#" + view.key)
        await tab.locator("#workspace").wait_for()
        assert tab.url == url and view.key not in await tab.content()
        assert "200 ms" in await tab.inner_text("#traceDetails")
        assert "A032" in await tab.inner_text("#alarms")
        assert await tab.locator("#points img").count() == 0
        p.labels["Q16.0"] = "工作指示灯"
        await tab.reload()
        await tab.locator("#workspace").wait_for()
        await tab.screenshot(path=output / "station.png", full_page=True)
        await tab.locator('[data-mode="Q"]').click()
        assert await tab.locator("#points tr").count() == 4
        await tab.fill("#search","夹紧")
        assert await tab.locator("#points tr").count() == 1
        await tab.locator("#points button").click()
        assert "Q15.1" in await tab.inner_text("#selected")
        await tab.fill("#search","")
        await tab.locator('[data-mode="all"]').click()
        await tab.locator("#events button").first.click()
        await tab.set_viewport_size({"width":390,"height":844})
        await tab.evaluate("window.scrollTo(0,0)")
        assert await tab.evaluate("document.documentElement.scrollWidth <= innerWidth")
        await tab.screenshot(path=output / "station-mobile.png", full_page=True)
        source[0]=None
        await expect(tab.locator("#alarmCount")).to_have_text("—")
        assert "A032" not in await tab.inner_text("#workspace")
        assert not await tab.locator("#points .on").count()
        await tab.route("**/station/state", lambda route: route.abort())
        await tab.locator("#workspace").wait_for(state="hidden")
        assert not errors, errors
        assert all(method=="GET" and address.startswith(url) for method,address in log)
        print("PASS demo, 200ms pulse, alarms, search, filtering, detail, mobile, offline, GET-only")
        await tab.close()
    finally:
        job.cancel()
        await asyncio.gather(job,return_exceptions=True)
        await runner.cleanup()


async def main():
    with tempfile.TemporaryDirectory() as td:
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(channel="msedge",headless=True)
            try:
                await exercise(browser, Path(sys.argv[1] if len(sys.argv)>1 else td))
            finally:
                await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
