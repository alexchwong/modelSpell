"""Offline developer UI check with generated identities and the real loopback callback."""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
import threading
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from playwright.async_api import async_playwright, expect

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

from chatgpt_fake import FakeKeyring, FakeOpenAI, install_keyring, sign_in
from ui.server import UIServer


async def check(browser, scenario):
    with TemporaryDirectory() as state:
        fake = FakeOpenAI()
        fake.install()
        server = UIServer(chatgpt_dir=state, chatgpt_storage="session")
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        context = None
        release = asyncio.Event()
        held = asyncio.Event()
        delivered = asyncio.Event()
        failure = []
        navigations = []
        launch_statuses = []
        fault = scenario
        try:
            context = await browser.new_context(service_workers="block")
            ui_origin = urlsplit(server.url).netloc

            def record_launch_status(response):
                url = urlsplit(response.url)
                if (url.scheme, url.netloc, url.path) == ("http", ui_origin, "/api/chatgpt/login"):
                    launch_statuses.append(response.status)

            context.on("response", record_launch_status)

            async def route_request(route):
                try:
                    operation = server.chatgpt.sign_in
                    attempt = operation.attempt if operation else None
                    if (attempt and route.request.url == attempt.authorization_url
                            and route.request.is_navigation_request()
                            and route.request.method == "GET"):
                        headers = await route.request.all_headers()
                        assert "referer" not in headers, "authorization referrer"
                        navigations.append(attempt)
                        await route.fulfill(status=200, content_type="text/html", body="<p>Synthetic consent</p>")
                        return
                    failure.append("unexpected browser destination")
                    await route.abort()
                except Exception:
                    failure.append("browser interception failed")
                    try:
                        await route.abort()
                    except Exception:
                        pass

            async def route_status(route):
                nonlocal fault
                action, fault = fault, "retry"
                if action == "reload failure":
                    await route.abort()
                    return
                try:
                    response = await route.fetch(max_redirects=0, timeout=5000)
                    held.set()
                    await asyncio.wait_for(release.wait(), timeout=10)
                    await route.fulfill(response=response)
                    delivered.set()
                except Exception:
                    failure.append("status interception failed")
                    await route.abort()

            def reconcile_request(raw):
                url = urlsplit(raw)
                return (fault != "retry" and bool(navigations) and url.netloc == ui_origin
                        and url.path == "/api/chatgpt/status" and "attempt_id" not in parse_qs(url.query))

            await context.route(lambda raw: (urlsplit(raw).scheme, urlsplit(raw).netloc) != ("http", ui_origin),
                                route_request)
            await context.route(reconcile_request, route_status)
            page = await context.new_page()
            page.set_default_timeout(6000)
            await page.goto(server.url)
            await page.locator("#open-settings").click()
            await page.locator("#kind").select_option("chatgpt_plan")
            await expect(page.locator("#chatgpt-storage")).to_contain_text("Session")
            sign_in = page.locator("#chatgpt-sign-in")
            status = page.locator("#chatgpt-status")

            async def authorize():
                async with context.expect_page(timeout=6000) as popup_event:
                    await sign_in.click()
                popup = await popup_event.value
                try:
                    await popup.get_by_text("Synthetic consent", exact=True).wait_for(timeout=8000)
                except Exception:
                    raise AssertionError(
                        f"popup interception · local launch status {launch_statuses} · "
                        f"matched {len(navigations)} · errors {len(failure)}") from None
                assert await popup.evaluate("window.opener === null"), "popup opener"
                attempt = navigations[-1]
                (code, _), query = await asyncio.to_thread(fake.browser, attempt)
                assert code == 200, "callback rejected"
                await popup.close()
                return query

            fake.id_overrides = {"nonce": None}
            first = await authorize()
            await expect(status).to_contain_text("identity_invalid", timeout=6000)
            await expect(status).to_contain_text("nonce_invalid")
            assert not any(req["path"].startswith("/v1/") for req in fake.requests), "unexpected plan dispatch"

            if scenario == "reload failure":
                retry_status = page.locator("#chatgpt-retry-status")
                await expect(retry_status).to_be_visible()
                await expect(sign_in).to_be_disabled()
                await retry_status.click()
                await expect(retry_status).to_be_hidden()
                await expect(status).to_contain_text("nonce_invalid")
                assert len(navigations) == 1, "status button started sign-in"
            if scenario == "stale reload":
                await asyncio.wait_for(held.wait(), timeout=6)
                await expect(sign_in).to_be_disabled()
                await page.locator("#kind").select_option("openai_compat")
                await page.locator("#kind").select_option("chatgpt_plan")
                await expect(sign_in).to_have_text("Sign in again")
                await expect(status).not_to_contain_text("nonce_invalid")
                release.set()
                await asyncio.wait_for(delivered.wait(), timeout=6)
                await expect(status).not_to_contain_text("nonce_invalid")
                await expect(sign_in).to_be_enabled()
                assert (await page.evaluate("state.kind")) == "lmstudio", "saved connection changed"
            await expect(sign_in).to_have_text("Sign in again")
            fake.id_overrides = {}
            second = await authorize()
            await expect(page.locator("#chatgpt-model")).to_have_value("gpt-test", timeout=6000)
            exchanges = [r["form"] for r in fake.requests if r["path"] == "/api/accounts/oauth/token"]
            assert len(navigations) == len(exchanges) == 2, "duplicate authorization"
            assert exchanges[0]["client_id"] == exchanges[1]["client_id"], "registration changed"
            assert all(first[key] != second[key] for key in ("state", "nonce", "code_challenge")), "stale transaction"
            assert exchanges[0]["code"] != exchanges[1]["code"], "code replay"
            assert [r["path"] for r in fake.requests if r["path"].startswith("/v1/")] == ["/v1/models"], "plan budget"
            assert not failure, "browser interception"
        finally:
            release.set()
            if context is not None:
                await context.close()
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)
            fake.close()


async def check_saved_storage_failure(browser, override):
    with TemporaryDirectory() as state:
        fake = FakeOpenAI()
        fake.install()
        keyring = FakeKeyring()
        install_keyring(None, keyring)
        with patch.dict(os.environ, {"XDG_CONFIG_HOME": state}):
            server = UIServer(chatgpt_dir=state if override else None)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        context = None
        try:
            await asyncio.to_thread(sign_in, fake, server.chatgpt.account_manager())
            keyring.fail_get = True
            context = await browser.new_context(service_workers="block")
            origin = urlsplit(server.url).netloc
            unexpected = []

            async def block(route):
                unexpected.append(True)
                await route.abort()

            await context.route(lambda url: (urlsplit(url).scheme, urlsplit(url).netloc) != ("http", origin), block)
            page = await context.new_page()
            page.set_default_timeout(6000)
            await page.goto(server.url)
            await page.locator("#open-settings").click()
            await page.locator("#kind").select_option("chatgpt_plan")
            await expect(page.locator("#chatgpt-storage")).to_contain_text("Secure · Linux Secret Service")
            status = page.locator("#chatgpt-status")
            command = "python -u -m ui --chatgpt-storage session"
            if override:
                command += " --chatgpt-state-dir PATH"
            await expect(status).to_contain_text(command + ".")
            assert state not in await status.text_content(), "private state directory displayed"
            assert not any(req["path"].startswith("/v1/") for req in fake.requests), "unexpected plan dispatch"
            assert not unexpected, "unexpected browser destination"
        finally:
            if context is not None:
                await context.close()
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)
            fake.close()


async def main(chromium):
    async with async_playwright() as driver:
        # The full Chromium browser exercises the popup navigation path used by the UI.
        # The headless shell did not deliver the redirected popup request to the context router.
        browser = await driver.chromium.launch(
            channel="chromium" if chromium is None else None, executable_path=chromium,
            args=["--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1", "--no-proxy-server"])
        try:
            for scenario in ("retry", "reload failure", "stale reload"):
                try:
                    await check(browser, scenario)
                except Exception as exc:
                    # Playwright exceptions can contain the private navigation URL.
                    detail = str(exc) if isinstance(exc, AssertionError) and str(exc).startswith("popup interception ·") else type(exc).__name__
                    raise SystemExit(f"FAIL ChatGPT browser {scenario} ({detail})") from None
                print(f"PASS ChatGPT browser {scenario}", flush=True)
            for override in (False, True):
                await check_saved_storage_failure(browser, override)
            print("PASS ChatGPT browser saved storage recovery", flush=True)
        finally:
            await browser.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chromium", help="use a local Chromium executable for offline development")
    try:
        asyncio.run(main(parser.parse_args().chromium))
    except Exception as exc:
        raise SystemExit(f"FAIL ChatGPT browser setup ({type(exc).__name__})") from None
