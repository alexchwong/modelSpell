"""Offline developer UI check with generated identities and the real loopback callback."""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
import threading
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from playwright.async_api import async_playwright, expect

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

from chatgpt_fake import FakeKeyring, FakeOpenAI, install_keyring, sign_in, sse, text_events
from modelspell.chatgpt import ChatGPTAccounts
from ui.server import CHATGPT_APP, UIServer


async def check(browser, scenario):
    with TemporaryDirectory() as state:
        fake = FakeOpenAI()
        fake.install()
        install_keyring(None, FakeKeyring())
        server = UIServer(chatgpt_dir=state)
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
            async def open_session():
                await page.locator("#open-settings").click()
                await page.locator("#kind").select_option("chatgpt_plan")
                await page.get_by_role("checkbox", name="Remember me").uncheck()

            await open_session()
            assert not fake.requests, "storage selection started provider work"
            assert await page.evaluate("chatDraft.mode") == "session"
            sign_in = page.locator("#chatgpt-sign-in")
            status = page.locator("#chatgpt-status")

            async def authorize(*, deliver=True, button=None):
                async with context.expect_page(timeout=6000) as popup_event:
                    await (button or sign_in).click()
                popup = await popup_event.value
                try:
                    await popup.get_by_text("Synthetic consent", exact=True).wait_for(timeout=8000)
                except Exception:
                    raise AssertionError(
                        f"popup interception · local launch status {launch_statuses} · "
                        f"matched {len(navigations)} · errors {len(failure)}") from None
                assert await popup.evaluate("window.opener === null"), "popup opener"
                attempt = navigations[-1]
                if deliver:
                    (code, _), query = await asyncio.to_thread(fake.browser, attempt)
                    assert code == 200, "callback rejected"
                else:
                    query = None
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
                await expect(page.locator("#kind")).to_be_disabled()
                await page.keyboard.press("Escape")
                await open_session()
                await expect(sign_in).to_have_text("Sign in again")
                await expect(status).not_to_contain_text("nonce_invalid")
                release.set()
                await asyncio.wait_for(delivered.wait(), timeout=6)
                await expect(status).not_to_contain_text("nonce_invalid")
                await expect(sign_in).to_be_enabled()
                assert (await page.evaluate("state.kind")) == "lmstudio", "saved connection changed"
            await expect(sign_in).to_have_text("Sign in again")
            fake.id_overrides = {}
            timed = scenario == "retry"
            if timed:
                fake.id_time_offsets = {"iat": 8}
                fake.token_server_time = time.time() + 20
            second = await authorize()
            if timed:
                await expect(status).to_contain_text("Checking token time")
                await expect(page.locator("#chatgpt-remember")).to_be_disabled()
                await expect(page.locator("#chatgpt-clock")).to_contain_text("behind the sign-in service")
                await expect(status).to_contain_text("Token time rechecked", timeout=10000)
            await expect(page.locator("#chatgpt-model")).to_have_value("gpt-test", timeout=10000)
            await expect(page.locator("#chatgpt-profile option:checked")).to_have_text("person@example.test")
            await expect(page.locator("#chatgpt-profile-row")).to_be_hidden()
            await expect(page.locator("#chatgpt-retry-storage")).to_be_hidden()
            exchanges = [r["form"] for r in fake.requests if r["path"] == "/api/accounts/oauth/token"]
            assert len(navigations) == len(exchanges) == 2, "duplicate authorization"
            assert exchanges[0]["client_id"] == exchanges[1]["client_id"], "registration changed"
            assert all(first[key] != second[key] for key in ("state", "nonce", "code_challenge")), "stale transaction"
            assert exchanges[0]["code"] != exchanges[1]["code"], "code replay"
            assert [r["path"] for r in fake.requests if r["path"].startswith("/v1/")] == ["/v1/models"], "plan budget"
            if timed:
                assert await page.evaluate("browserClockOffset(110000, [100000, 0], [100500, 500])") == -9
                assert await page.evaluate("browserClockOffset(90000, [100000, 0], [100500, 500])") == 9
                assert await page.evaluate("browserClockOffset(95000, [100000, 0], [100500, 500])") == 4
                assert await page.evaluate("browserClockOffset(9000000, [100000, 0], [100500, 500])") == -3600
                for expression in (
                    'browserClockOffset("90000", [100000, 0], [100500, 500])',
                    "browserClockOffset(90000, [100000, 0], [103000, 3000])",
                    "browserClockOffset(90000, [100000, 0], [103000, 500])",
                    "browserClockOffset(90000, [100000, undefined], [100500, undefined])",
                ):
                    assert await page.evaluate(expression) is None

                await page.locator("#save").click()
                await expect(page.locator("#send")).to_be_enabled()
                await page.locator("#open-settings").click()
                await expect(page.locator("#chatgpt-model")).to_have_value("gpt-test")
                fake.catalog["models"] = [{"slug": "gpt-alternative", "display_name": "Alternative", "visibility": "list"}]
                await page.locator("#load-models").click()
                await expect(page.locator("#settings-msg")).to_contain_text("previous model is no longer listed")
                await expect(page.locator("#save")).to_be_disabled()

                held_catalog = asyncio.Event()
                release_catalog = asyncio.Event()
                delivered_catalog = asyncio.Event()

                async def delay_catalog(route):
                    response = await route.fetch(max_redirects=0, timeout=5000)
                    held_catalog.set()
                    await asyncio.wait_for(release_catalog.wait(), 5)
                    await route.fulfill(response=response)
                    delivered_catalog.set()

                models_url = f"http://{ui_origin}/api/models"
                await context.route(models_url, delay_catalog, times=1)
                await page.locator("#load-models").click()
                await asyncio.wait_for(held_catalog.wait(), 6)
                await page.locator("#chatgpt-remember").click()
                await expect(page.locator("#chatgpt-storage")).to_contain_text("for this session only")
                release_catalog.set()
                await asyncio.wait_for(delivered_catalog.wait(), 6)
                await expect(page.locator("#chatgpt-model")).to_have_value("")
                await authorize(deliver=False)
                await expect(status).to_contain_text("Complete sign-in in your browser")
                await page.locator("#chatgpt-cancel").click()
                await expect(status).to_contain_text("sign_in_cancelled")
                await page.keyboard.press("Escape")
                assert await page.evaluate("state.model") == "gpt-test"

                await page.locator("#prompt").fill("Synthetic browser smoke")
                await page.locator("#send").click()
                await expect(page.locator("#status")).to_contain_text("finish=stop")
                stop_release = threading.Event()

                def stream(handler):
                    handler.send_response(200)
                    handler.send_header("Content-Type", "text/event-stream")
                    handler.end_headers()
                    handler.wfile.write(sse(*text_events()[:2]))
                    handler.wfile.flush()
                    stop_release.wait(8)

                fake.responses.append(stream)
                await page.locator("#send").click()
                try:
                    await expect(page.locator("#status")).to_contain_text("streaming")
                    await page.locator("#stop").click()
                    await expect(page.locator("#status")).to_contain_text("stopped")
                finally:
                    stop_release.set()
                await page.locator("#open-settings").click()
                await page.locator("#chatgpt-sign-out").click()
                await expect(status).to_contain_text("Local credentials cleared")
                await expect(status).to_contain_text("Restart is safe")
                await expect(status).to_contain_text("Remote revocation confirmed")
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
            state_dir = Path(state) if override else Path(state) / "modelspell-ui"
            with ChatGPTAccounts(CHATGPT_APP, state_dir=state_dir, storage="secure") as accounts:
                profile = await asyncio.to_thread(sign_in, fake, accounts)
                accounts.save_connection(profile, "gpt-test")
            preference = (state_dir / "connection.json").read_bytes()
            server = UIServer(chatgpt_dir=state if override else None)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        context = None
        try:
            secure = server.chatgpt.account_manager("secure")
            keyring.locked = override
            keyring.fail_get = not override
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
            status = page.locator("#chatgpt-status")
            error = status
            await expect(page.locator("#chatgpt-remember")).to_be_checked()
            await expect(error).to_contain_text("secure_storage_unavailable")
            await expect(page.locator("#chatgpt-retry-storage")).to_be_visible()
            await page.locator("#chatgpt-retry-storage").click()
            await expect(error).to_contain_text("secure_storage_unavailable")
            if override:
                await expect(page.locator("#chatgpt-sign-out")).to_be_enabled()
                await expect(page.locator("#chatgpt-sign-out")).to_be_visible()
                await expect(page.locator("#send")).to_be_disabled()
                keyring.locked = False
                await page.locator("#chatgpt-retry-storage").click()
                await expect(page.locator("#send")).to_be_enabled()
                await page.keyboard.press("Escape")
                await expect(page.locator("#send")).to_be_enabled()
                assert await page.evaluate("state.model") == "gpt-test"
                assert (state_dir / "connection.json").read_bytes() == preference
                assert not any(req["path"].startswith("/v1/") for req in fake.requests)
                assert not unexpected
                return
            started, release, delivered = asyncio.Event(), asyncio.Event(), asyncio.Event()

            async def delayed_retry(route):
                started.set()
                await asyncio.wait_for(release.wait(), 8)
                await route.fulfill(json={"available": True})
                delivered.set()

            await context.route(f"http://{origin}/api/chatgpt/secure-availability", delayed_retry, times=1)
            await page.locator("#chatgpt-retry-storage").click()
            await asyncio.wait_for(started.wait(), 6)
            await page.locator("#chatgpt-remember").uncheck()
            release.set()
            await asyncio.wait_for(delivered.wait(), 6)
            await expect(page.locator("#chatgpt-remember")).to_be_enabled()
            await expect(page.locator("#chatgpt-remember")).not_to_be_checked()
            await expect(page.locator("#chatgpt-sign-in")).to_be_visible()
            assert server.chatgpt.accounts["secure"] is secure and "session" in server.chatgpt.accounts
            assert (state_dir / "connection.json").read_bytes() == preference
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


async def check_secure_availability(browser):
    with TemporaryDirectory() as state:
        keyring = FakeKeyring()
        install_keyring(None, keyring)
        keyring.locked = True
        server = UIServer(chatgpt_dir=state)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        release = asyncio.Event()
        try:
            context = await browser.new_context(service_workers="block")
            origin = f"http://{urlsplit(server.url).netloc}"
            await context.route(lambda url: not url.startswith(origin + "/"), lambda route: route.abort())
            started, delivered = asyncio.Event(), asyncio.Event()

            async def old_probe(route):
                started.set()
                await asyncio.wait_for(release.wait(), 12)
                await route.fulfill(json={"available": True})
                delivered.set()

            await context.route(origin + "/api/chatgpt/secure-availability", old_probe, times=1)
            page = await context.new_page()
            page.set_default_timeout(6000)
            await page.goto(server.url)

            async def open_picker():
                await page.locator("#open-settings").click()
                await page.locator("#kind").select_option("chatgpt_plan")

            remember = page.get_by_role("checkbox", name="Remember me")
            details = page.locator("#chatgpt-storage-details")
            await open_picker()
            await asyncio.wait_for(started.wait(), 6)
            await expect(remember).to_be_checked()
            await expect(page.locator("#chatgpt-sign-in")).to_be_hidden()
            await page.keyboard.press("Escape")
            await open_picker()
            await expect(details).to_contain_text("unencrypted file")
            release.set()
            await asyncio.wait_for(delivered.wait(), 6)
            await expect(page.locator("#chatgpt-sign-in")).to_be_enabled()
            await expect(page.locator("#chatgpt-retry-storage")).to_be_hidden()
            assert await page.evaluate("chatDraft.mode") == "file"
            assert "secure" not in server.chatgpt.accounts and not keyring.calls
            keyring.locked = False
            await page.keyboard.press("Escape")
            await open_picker()
            await expect(details).to_contain_text("system keyring")
            await expect(page.locator("#chatgpt-sign-in")).to_be_enabled()
            assert await page.evaluate("chatDraft.mode") == "secure"
            await context.close()
        finally:
            release.set()
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)


async def check_api_driven_options(browser):
    """Exercise the browser projection without adding a production storage backend."""
    with TemporaryDirectory() as state:
        server = UIServer(chatgpt_dir=state)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            context = await browser.new_context(service_workers="block")
            origin = f"http://{urlsplit(server.url).netloc}"
            await context.route(lambda url: not url.startswith(origin + "/"), lambda route: route.abort())
            selected = []
            permitted = ["choose_storage"]
            profiles = [{"id": "fixture", "label": "Fixture"}]

            async def state_options(route):
                reply = await route.fetch()
                data = await reply.json()
                data["chatgpt_storage_options"].insert(0, {
                    "id": "fixture-option", "label": "Fixture storage", "persistent": True,
                    "recommended": False, "available": True, "disclosure": "Synthetic only",
                })
                data["chatgpt_draft_override"] = "fixture-option"
                await route.fulfill(response=reply, json=data)

            async def status(route):
                query = parse_qs(urlsplit(route.request.url).query)
                selected.append(query["storage"][0])
                actions = [action for action in permitted
                           if action != "save" or query.get("model_selected") == ["1"]]
                await route.fulfill(json={
                    "profiles": profiles,
                    "selected": {"id": "fixture", "credential_state": "ready"},
                    "guidance": {"actions": actions, "message": "Fixture status"},
                })

            await context.route(origin + "/api/state", state_options)
            await context.route(origin + "/api/chatgpt/status?*", status)
            await context.route(origin + "/api/models", lambda route: route.fulfill(
                json={"models": [{"id": "fixture-unfamiliar-model"}]}))
            page = await context.new_page()
            page.set_default_timeout(6000)
            await page.goto(server.url)
            await page.locator("#open-settings").click()
            await page.locator("#kind").select_option("chatgpt_plan")
            await page.locator("#chatgpt-remember").check()
            await expect(page.locator("#chatgpt-status")).to_have_text("Fixture status")
            assert selected == ["fixture-option"]
            await expect(page.locator("#chatgpt-profile-row")).to_be_hidden()
            await expect(page.locator("#load-models")).to_be_disabled()
            profiles.append({"id": "second", "label": "Second"})
            permitted[:] = ["choose_storage", "select_profile", "list_models", "save", "unrecognized_action"]
            await page.locator("#chatgpt-remember").uncheck()
            await page.locator("#chatgpt-remember").check()
            await expect(page.locator("#load-models")).to_be_enabled()
            await expect(page.locator("#chatgpt-model")).to_have_value("fixture-unfamiliar-model")
            await expect(page.locator("#chatgpt-profile")).to_be_visible()
            await expect(page.locator("#chatgpt-profile")).to_be_enabled()
            await expect(page.locator("#save")).to_be_enabled()
            await context.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)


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
            await check_secure_availability(browser)
            print("PASS ChatGPT browser secure availability and retry", flush=True)
            await check_api_driven_options(browser)
            print("PASS ChatGPT browser API-driven controls", flush=True)
        finally:
            await browser.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chromium", help="use a local Chromium executable for offline development")
    try:
        asyncio.run(main(parser.parse_args().chromium))
    except Exception as exc:
        raise SystemExit(f"FAIL ChatGPT browser setup ({type(exc).__name__})") from None
