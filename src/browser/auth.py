"""Authentication management for MoneyForward ME.

This module handles login, email OTP, account selector, session validation,
and automatic re-authentication for MoneyForward ME.

Login flow: Email page → Password page → Email OTP (risk-based) → Account Selector → Dashboard
"""

import asyncio
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import structlog
from playwright.async_api import Page
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from src.browser.context import BrowserManager
from src.config import settings

logger = structlog.get_logger(__name__)

OTP_CODE_FILE = Path("/tmp/mf-otp-code.txt")


class AuthenticationError(Exception):
    """Raised when authentication fails or cannot be verified."""

    pass


class AuthManager:
    """Manages authentication and session state for MoneyForward ME.

    Handles the complete login flow including:
    1. Email entry (separate page)
    2. Password entry (separate page, uses JS click to bypass overlay)
    3. Email OTP (risk-based, reads code from /tmp/mf-otp-code.txt)
    4. Account selector (selects the current account)
    """

    def __init__(self, browser: BrowserManager, selectors: dict[str, Any]) -> None:
        self.browser = browser
        self.selectors = selectors["auth"]
        self.portfolio = selectors["portfolio"]["url"]
        self._lock = asyncio.Lock()
        self._pending = Path(settings.browser_context_dir) / ".mf-login-pending"

    async def _probe(self, page: Page) -> bool:
        response = await page.goto(self.portfolio, wait_until="domcontentloaded")
        status = response.status if response else None
        url = page.url.split("?")[0].split("#")[0]
        valid = status == 200 and url == self.portfolio
        logger.info(
            "session_validity_checked",
            is_valid=valid,
            status=status,
            at_portfolio=url == self.portfolio,
            at_sign_in=url == self.selectors["login_url"],
        )
        if valid:
            self._pending.unlink(missing_ok=True)
        elif status != 200:
            raise AuthenticationError(f"Session check failed (HTTP {status})")
        return valid

    async def is_session_valid(self) -> bool:
        async with self._lock:
            page = await self.browser.new_page()
            try:
                return await self._probe(page)
            except Exception as exc:
                logger.warning("session_validation_error", error=type(exc).__name__)
                return False
            finally:
                await page.close()

    async def login(self) -> bool:
        await self.ensure_authenticated()
        return True

    async def ensure_authenticated(self) -> None:
        async with self._lock:
            page = await self.browser.new_page()
            try:
                if await self._probe(page):
                    return
                if page.url.split("?")[0] in (
                    "https://moneyforward.com/",
                    self.selectors["me_sign_in_url"],
                ):
                    await page.goto(self.selectors["me_sign_in_url"], wait_until="domcontentloaded")
                if page.url.split("?")[0] == self.selectors["login_url"]:
                    if self._pending.exists():
                        raise AuthenticationError(
                            "Previous login unconfirmed. Check credentials and sign in manually."
                        )
                    await self._enter_email(page)
                    await page.wait_for_selector(self.selectors["password_input"], timeout=10000)
                    if urlsplit(
                        page.url
                    ).netloc != "id.moneyforward.com" or not page.url.startswith("https://"):
                        raise AuthenticationError("Unexpected password page")
                    # Why: Persist before submission so a cancelled call or restart cannot repeat it.
                    self._pending.touch(exist_ok=False)
                    await self._enter_password(page)
                    await self._handle_email_otp(page)
                await self._handle_account_selector(page)
                url = urlsplit(page.url)
                if url.netloc == "id.moneyforward.com" and url.path in ("/", "/me"):
                    await page.goto(self.selectors["me_sign_in_url"], wait_until="domcontentloaded")
                    await self._handle_account_selector(page)
                if not await self._probe(page):
                    raise AuthenticationError("MoneyForward ME session not confirmed")
            except AuthenticationError:
                raise
            except Exception as exc:
                raise AuthenticationError(
                    f"Session check or login failed ({type(exc).__name__})"
                ) from exc
            finally:
                await page.close()

    async def _enter_email(self, page: Page) -> None:
        """Enter email on the login page."""
        logger.debug("entering_email")
        email_input = self.selectors["email_input"]
        await page.wait_for_selector(email_input, timeout=10000)

        # Type with human-like delay to avoid bot detection
        await page.fill(email_input, "")
        await page.type(email_input, settings.mf_email, delay=50)

        # Use JS click to bypass overlay interception
        async with page.expect_navigation(wait_until="domcontentloaded"):
            await page.evaluate(
                "s => document.querySelector(s).click()", self.selectors["submit_button"]
            )
        logger.debug("email_entered")

    async def _enter_password(self, page: Page) -> None:
        """Enter password on the password page."""
        logger.debug("entering_password")
        password_input = self.selectors["password_input"]

        # Type with human-like delay
        await page.fill(password_input, "")
        await page.type(password_input, settings.mf_password.get_secret_value(), delay=50)

        # Use JS click to bypass overlay interception
        async with page.expect_navigation(wait_until="domcontentloaded"):
            await page.evaluate(
                "s => document.querySelector(s).click()", self.selectors["submit_button"]
            )
        logger.debug("password_entered")

    async def _handle_email_otp(self, page: Page) -> None:
        """Handle email OTP if required (risk-based additional auth).

        Waits for OTP code to be written to /tmp/mf-otp-code.txt.
        """
        # Check if we're on the OTP page
        if "email_otp" not in page.url:
            logger.debug("otp_not_required")
            return

        logger.info("otp_required")

        # Clean up any previous OTP file
        if OTP_CODE_FILE.exists():
            OTP_CODE_FILE.unlink()

        logger.info("otp_waiting_for_code", file=str(OTP_CODE_FILE))

        # Wait for OTP code file (up to 120 seconds)
        otp_code = None
        for _ in range(120):
            if OTP_CODE_FILE.exists():
                otp_code = OTP_CODE_FILE.read_text().strip()
                if otp_code:
                    break
            await asyncio.sleep(1)

        if not otp_code:
            raise AuthenticationError("OTP code not provided within 120 seconds")

        logger.info("otp_code_received", code_length=len(otp_code))

        # Clean up
        OTP_CODE_FILE.unlink(missing_ok=True)

        # Enter OTP
        otp_input = self.selectors["otp_input"]
        await page.wait_for_selector(otp_input, timeout=5000)
        await page.fill(otp_input, otp_code)

        # JS click like the password step: an overlay intercepts real clicks on #submitto
        await page.evaluate("s => document.querySelector(s).click()", self.selectors["otp_submit"])

        # Accepted only once we leave email_otp; a wrong code re-renders the same URL
        try:
            await page.wait_for_url(lambda url: "email_otp" not in url, timeout=30000)
        except PlaywrightTimeoutError:
            body_text = await page.inner_text("body")
            if "誤っています" in body_text:
                raise AuthenticationError("OTP code was incorrect") from None
            raise AuthenticationError("OTP submitted but still on email_otp") from None
        await page.wait_for_load_state("domcontentloaded")

        logger.info("otp_success")

    async def _handle_account_selector(self, page: Page) -> None:
        """Handle account selector page if shown."""
        url = urlsplit(page.url)
        if url.netloc != "id.moneyforward.com" or "account_selector" not in url.path:
            return

        # Why: The sign_in link selects a different account and restarts authentication.
        button = page.locator(
            'form:has(input[name="mfid_user[email]"]) button, form[action*="oauth/authorize"] button'
        )
        await button.click(timeout=10000)
        await page.wait_for_load_state("domcontentloaded")
