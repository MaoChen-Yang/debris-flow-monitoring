"""Replay mode: recorded clock, no backend calls, visible disclaimer, clean ending."""
from __future__ import annotations


def _open(page, query: str = "replay=1") -> list[str]:
    bad: list[str] = []
    page.on("request", lambda r: bad.append(r.url) if "/api/" in r.url or "cctv.json" in r.url else None)
    page.on("response", lambda r: bad.append(f"{r.status} {r.url}") if r.status >= 400 else None)
    page.goto(f"{page._base_url}/web_gis/console.html?{query}")
    page.wait_for_function("typeof S !== 'undefined' && S.view.length > 0")
    return bad


def test_replay_shows_recording_without_backend(console_page) -> None:
    page = console_page
    bad = _open(page)
    page.wait_for_function("document.querySelector('#d-img')?.naturalWidth > 0")
    banner = page.inner_text(".demo-banner")
    assert "錄影回放" in banner and "非官方警報" in banner
    assert page.title().startswith("【錄影回放】")
    assert page.inner_text("#conn-txt") == "回放中"
    assert page.evaluate("S.view.length === replayData.cameras.length")
    assert page.evaluate("nowMs() >= replayClock.startMs && nowMs() <= replayClock.endMs")
    assert page.evaluate("S.view.filter(v => v.link === 'live').length") > 0
    assert page.locator("#d-img-toggle").is_hidden()
    assert page.locator("#queue .row, #queue button").count() > 10
    assert bad == []


def test_replay_never_shows_future_rows(console_page) -> None:
    page = console_page
    _open(page)
    assert page.evaluate(
        "replayData.cameras.every(c => replaySeries(c.name).every(p => p.t <= nowMs()))"
    )


def test_replay_ends_and_offers_restart(console_page) -> None:
    page = console_page
    _open(page)
    assert page.locator("#replay-again").is_hidden()
    page.evaluate("replayClock.openedAt -= 24 * 3600 * 1000")
    page.locator("#replay-again").wait_for(state="visible", timeout=20000)
    assert page.inner_text("#conn-txt") == "回放結束"
    page.locator("#replay-again").click()
    page.wait_for_function("typeof S !== 'undefined' && S.view.length > 0 && !replayEnded()")


def test_demo_stays_fictional(console_page) -> None:
    page = console_page
    _open(page, "demo=1")
    assert page.evaluate("replayData === null && S.view.every(v => v.name.startsWith('示範') || !!demoData)")


def test_wall_tiles_keep_their_height_with_many_stations(console_page) -> None:
    page = console_page
    _open(page)
    page.keyboard.press("2")
    page.locator(".tile").first.wait_for(state="visible")
    squashed = page.evaluate(
        "[...document.querySelectorAll('.tile')].filter(t => t.scrollHeight > t.clientHeight + 1).length"
    )
    assert squashed == 0
