"""Email OTP step against local fixtures of the real email_otp page (no network)."""

import asyncio
from pathlib import Path

import pytest
import yaml
from playwright.async_api import async_playwright

from src.browser import auth as auth_mod
from src.browser.auth import AuthenticationError, AuthManager

SELECTORS = yaml.safe_load((Path(__file__).parents[1] / "src" / "selectors.yaml").read_text())
OTP_URL = "https://id.moneyforward.com/email_otp"
HTML = "text/html; charset=utf-8"

# Shape observed on the live page (2026-12): no type on the input, a <button> without type
CURRENT_FORM = """<form action="/email_otp" method="post">
<input type="hidden" name="_method" value="put">
<input name="email_otp" id="email_otp" autocomplete="one-time-code" inputmode="numeric">
<button id="submitto">認証する</button></form>{msg}"""
LEGACY_FORM = """<form action="/email_otp" method="post">
<input type="text" name="mfid_user[code]"><input type="submit" value="送信"></form>{msg}"""


async def run_otp(form: str, good_code: str, typed_code: str, otp_file: Path) -> str:
    async with async_playwright() as p:
        browser = await p.chromium.launch()
        page = await browser.new_page()

        async def id_site(route):
            if route.request.method == "POST":
                if good_code in (route.request.post_data or ""):
                    # a fulfilled 302 skips routing for its target, so navigate from script instead
                    await route.fulfill(content_type=HTML, body='<script>location.href="https://moneyforward.com/"</script>')
                else:
                    await route.fulfill(content_type=HTML, body=form.format(msg="コードが誤っています"))
            else:
                await route.fulfill(content_type=HTML, body=form.format(msg=""))

        await page.route("**/*", lambda route: route.abort())  # no real network; later routes win
        await page.route("https://id.moneyforward.com/**", id_site)
        await page.route(
            "https://moneyforward.com/**",
            lambda route: route.fulfill(content_type=HTML, body="ok"),
        )
        await page.goto(OTP_URL)

        manager = AuthManager(None, SELECTORS)  # type: ignore[arg-type]

        async def write_code_later():
            await asyncio.sleep(0.3)  # after _handle_email_otp has removed any stale file
            otp_file.write_text(typed_code)

        try:
            await asyncio.gather(manager._handle_email_otp(page), write_code_later())
            return page.url
        finally:
            await browser.close()


@pytest.fixture
def otp_file(tmp_path, monkeypatch):
    path = tmp_path / "otp.txt"
    monkeypatch.setattr(auth_mod, "OTP_CODE_FILE", path)
    return path


@pytest.mark.parametrize("form", [CURRENT_FORM, LEGACY_FORM], ids=["current", "legacy"])
async def test_otp_accepted_leaves_email_otp(form, otp_file):
    url = await run_otp(form, "123456", "123456", otp_file)
    assert "email_otp" not in url


async def test_wrong_otp_raises(otp_file):
    with pytest.raises(AuthenticationError, match="incorrect"):
        await run_otp(CURRENT_FORM, "123456", "000000", otp_file)
