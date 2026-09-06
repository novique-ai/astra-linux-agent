from __future__ import annotations

import pytest

from astra_linux_agent.browser import BrowserLauncher, BrowserSession
from astra_linux_agent.policy.intent import Intent

pytestmark = [pytest.mark.live_browser, pytest.mark.asyncio]


async def _allow_for_live_test(_intent: Intent) -> None:
    """Stand in for the policy router in this explicitly opted-in live test."""


async def test_live_browser_semantic_lane() -> None:
    async with (
        BrowserLauncher(headless=True, authorizer=_allow_for_live_test) as browser,
        await BrowserSession.create(browser, authorizer=_allow_for_live_test) as session,
    ):
        await session.navigate(
            "data:text/html,<title>Semantic Lane</title><button id='b'>Go</button>"
            "<input id='i'><main>Hello browser</main>"
        )
        assert await session.title() == "Semantic Lane"
        assert "Hello browser" in await session.read_text(max_chars=1_000)
        buttons = await session.find("#b")
        assert buttons[0].tag == "button"
        await session.click(buttons[0])
        await session.type_text("#i", "typed")
        assert await session.evaluate("document.querySelector('#i').value") == "typed"
        assert "button" in await session.dom_snapshot(max_chars=10_000)
        png = await session.screenshot()
        assert png.startswith(b"\x89PNG\r\n\x1a\n")
        assert session.download_dir() == browser.profile_dir / "Downloads"


async def test_live_browser_tabs_and_exclusive_lock() -> None:
    async with (
        BrowserLauncher(headless=True, authorizer=_allow_for_live_test) as browser,
        await BrowserSession.create(browser, authorizer=_allow_for_live_test) as session,
    ):
        async with session.exclusive():
            tab = await session.new_tab("data:text/html,<title>Second</title>")
            await session.switch_tab(tab.target_id)
            await session.wait_for_selector("body", timeout=10)
            assert await session.title() == "Second"
        tabs = await session.list_tabs()
        assert any(item.target_id == tab.target_id for item in tabs)
        await session.close_tab(tab.target_id)
