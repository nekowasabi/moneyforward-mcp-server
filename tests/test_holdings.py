"""Tests for stock and investment trust holdings (all data is made up)."""

from pathlib import Path
from unittest.mock import AsyncMock

import pytest
import yaml

from src.browser.scraper import MoneyForwardScraper, ScraperError, parse_holdings_html
from src.tools.assets import get_holdings

SELECTORS = yaml.safe_load(
    (Path(__file__).parent.parent / "src/selectors.yaml").read_text(encoding="utf-8")
)

STOCKS = """<table><thead><tr>
<th>銘柄コード</th><th>銘柄名</th><th>保有数</th><th>平均取得単価</th><th>現在値</th>
<th>評価額</th><th>前日比</th><th>評価損益</th><th>評価損益率</th>
<th>保有金融機関</th><th>取得日</th><th>変更</th><th>削除</th></tr></thead>
<tbody><tr><td>0000</td><td>テスト株式</td><td class="number">10</td><td>1,234.5</td>
<td>1,300</td><td>13,000円</td><td>-</td><td><span>
655円 </span></td><td><span> 5.31% </span></td><td>テスト証券</td><td> </td>
<td></td><td></td></tr></tbody></table>"""

TRUSTS = """<table><thead><tr>
<th>銘柄名</th><th>保有数</th><th>平均取得単価</th><th>基準価額</th><th>評価額</th>
<th>前日比</th><th>評価損益</th><th>評価損益率</th><th>保有金融機関</th><th>取得日</th>
<th>変更</th><th>削除</th></tr></thead>
<tbody><tr><td>テスト投信</td><td>20,000</td><td>11,000</td><td>10,000</td><td>20,000円</td>
<td>-100円</td><td>-2,000円</td><td>-9.09%</td><td>テスト証券</td><td></td>
<td></td><td></td></tr></tbody></table>"""


def _scraper(labels: list[str], tables: dict[str, str]) -> MoneyForwardScraper:
    async def query_selector(selector: str) -> AsyncMock | None:
        html = tables.get(selector)
        return AsyncMock(evaluate=AsyncMock(return_value=html)) if html else None

    page = AsyncMock()
    page.query_selector.side_effect = query_selector
    page.query_selector_all.return_value = [
        AsyncMock(inner_text=AsyncMock(return_value=label)) for label in labels
    ]
    browser = AsyncMock()
    browser.new_page.return_value = page
    return MoneyForwardScraper(browser, AsyncMock(), SELECTORS)


def _cache() -> AsyncMock:
    cache = AsyncMock()
    cache.get.return_value = None
    return cache


async def test_get_holdings_returns_stocks_and_trusts() -> None:
    scraper = _scraper(
        ["株式(現物)", "投資信託"],
        {"#portfolio_det_eq table": STOCKS, "#portfolio_det_mf table": TRUSTS},
    )

    response = await get_holdings(scraper, _cache())

    assert response["status"] == "success"
    assert response["data"]["stocks"] == [
        {
            "code": "0000",
            "name": "テスト株式",
            "quantity": 10,
            "average_cost": 1234.5,
            "current_price": 1300,
            "value_jpy": 13000,
            "daily_change_jpy": None,
            "profit_loss_jpy": 655,
            "profit_loss_percent": 5.31,
            "institution": "テスト証券",
            "acquired_on": None,
        }
    ]
    assert response["data"]["investment_trusts"] == [
        {
            "name": "テスト投信",
            "quantity": 20000,
            "average_cost": 11000,
            "current_price": 10000,
            "value_jpy": 20000,
            "daily_change_jpy": -100,
            "profit_loss_jpy": -2000,
            "profit_loss_percent": -9.09,
            "institution": "テスト証券",
            "acquired_on": None,
        }
    ]


async def test_get_holdings_is_empty_when_not_held() -> None:
    data = await _scraper(["預金・現金"], {}).get_holdings()

    assert data["stocks"] == []
    assert data["investment_trusts"] == []


async def test_get_holdings_errors_when_held_but_table_missing() -> None:
    scraper = _scraper(["株式(現物)", "投資信託"], {"#portfolio_det_eq table": STOCKS})

    response = await get_holdings(scraper, _cache())

    assert response["status"] == "error"
    assert "investment_trusts" in response["error"]["message"]


@pytest.mark.parametrize(
    "html",
    [
        "<table></table>",
        TRUSTS.replace("評価額", "時価"),
        TRUSTS.replace("<td>-100円</td>", ""),
    ],
)
def test_parse_holdings_rejects_unexpected_layout(html: str) -> None:
    with pytest.raises(ScraperError):
        parse_holdings_html(html)
