import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from src.browser.auth import AuthenticationError, AuthManager
from src.config import settings

PORTFOLIO = "https://moneyforward.com/bs/portfolio"
SIGN_IN = "https://id.moneyforward.com/sign_in"
SELECTORS = {
    "auth": {
        "login_url": SIGN_IN,
        "me_sign_in_url": "https://moneyforward.com/sign_in",
        "password_input": "input",
    },
    "portfolio": {"url": PORTFOLIO},
}


@pytest.fixture
def browser(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "browser_context_dir", str(tmp_path))
    page = AsyncMock(url=SIGN_IN)
    page.goto.return_value = Mock(status=200)
    return AsyncMock(new_page=AsyncMock(return_value=page))


@pytest.mark.parametrize("status", [403, 503, None])
async def test_probe_error_never_signs_in(browser, status):
    page = browser.new_page.return_value
    page.url = PORTFOLIO
    if status:
        page.goto.return_value.status = status
    else:
        page.goto.side_effect = TimeoutError()
    manager = AuthManager(browser, SELECTORS)
    with pytest.raises(AuthenticationError):
        await manager.ensure_authenticated()
    page.goto.assert_awaited_once()


async def test_password_failure_blocks_other_calls_and_restarts(browser, monkeypatch):
    password = AsyncMock(side_effect=AuthenticationError("rejected"))
    monkeypatch.setattr(AuthManager, "_enter_email", AsyncMock())
    monkeypatch.setattr(AuthManager, "_enter_password", password)
    manager = AuthManager(browser, SELECTORS)
    results = await asyncio.gather(
        manager.ensure_authenticated(), manager.ensure_authenticated(), return_exceptions=True
    )
    assert all(isinstance(result, AuthenticationError) for result in results)
    with pytest.raises(AuthenticationError):
        await AuthManager(browser, SELECTORS).ensure_authenticated()
    password.assert_awaited_once()
    browser.new_page.return_value.url = PORTFOLIO
    assert await manager.is_session_valid()
    browser.new_page.return_value.url = SIGN_IN
    with pytest.raises(AuthenticationError):
        await manager.ensure_authenticated()
    assert password.await_count == 2


async def test_id_to_me_with_current_account(tmp_path, monkeypatch):
    from pathlib import Path

    import yaml
    from playwright.async_api import async_playwright
    from pydantic import SecretStr

    monkeypatch.setattr(settings, "browser_context_dir", str(tmp_path))
    monkeypatch.setattr(settings, "mf_email", "test@example.org")
    monkeypatch.setattr(settings, "mf_password", SecretStr("dummy"))
    selectors = yaml.safe_load((Path(__file__).parents[1] / "src/selectors.yaml").read_text())
    pages = {
        "/sign_in": '<form action="/password" method="post"><input name="mfid_user[email]"><button id="submitto">next</button></form>',
        "/password": '<form action="/me" method="post"><input name="mfid_user[password]"><button id="submitto">ok</button></form>',
        "/me": "ID",
        "/account_selector": '<a href="/sign_in">other</a><form action="https://moneyforward.com/oauth/authorize"><button>current</button></form>',
        "/oauth/authorize": "ME",
        "/bs/portfolio": "portfolio",
    }
    async with async_playwright() as playwright:
        chromium = await playwright.chromium.launch()
        page = await chromium.new_page()
        await page.route(
            "**/*",
            lambda route: route.fulfill(
                content_type="text/html",
                body=pages["/" + route.request.url.split("/", 3)[3].split("?")[0]],
            ),
        )
        goto = page.goto
        redirects = {
            PORTFOLIO: SIGN_IN,
            selectors["auth"]["me_sign_in_url"]: "https://id.moneyforward.com/account_selector",
        }

        async def navigate(url, **kwargs):
            return await goto(redirects.pop(url, url), **kwargs)

        monkeypatch.setattr(page, "goto", navigate)
        manager = AuthManager(AsyncMock(new_page=AsyncMock(return_value=page)), selectors)
        assert await manager.login()
        assert not (tmp_path / ".mf-login-pending").exists()
        assert not redirects
        await chromium.close()
