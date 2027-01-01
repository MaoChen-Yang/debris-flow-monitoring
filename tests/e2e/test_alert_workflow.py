"""Interactive e2e tests covering A (sticky confirm), B (alerts/sound), C (keyboard/dialog), D (offline display)."""
from __future__ import annotations

import pytest

from conftest import REPO_ROOT
from helpers import FIXED_BASE, LiveMock, element_center_hits, make_fictional_fleet, make_status

DEMO_RED_CAM = "示範溪中游觀測站"


def _open_demo(page, *, query: str = "", viewport: tuple[int, int] = (1440, 900)):
    page.set_viewport_size({"width": viewport[0], "height": viewport[1]})
    suffix = "&" + query if query else ""
    page.goto(f"{page._base_url}/web_gis/console.html?demo=1&base=svg{suffix}")
    if "cam=" in query and viewport[0] <= 1100:
        page.wait_for_selector("#d-ack")
    else:
        page.wait_for_selector("#queue .q-row")


def _open_live(
    page,
    mock: LiveMock,
    *,
    viewport: tuple[int, int] = (1440, 900),
    init_script: str | None = None,
    use_clock: bool = False,
):
    page.set_viewport_size({"width": viewport[0], "height": viewport[1]})
    if init_script:
        page.add_init_script(init_script)
    if use_clock:
        page.clock.install(time=FIXED_BASE)
    mock.attach(page)
    page.goto(f"{page._base_url}/web_gis/console.html?base=svg")
    page.wait_for_selector("#queue .sec-head, #queue .q-row")


def _trigger_poll(page, use_clock: bool = False):
    if use_clock:
        page.clock.run_for(5500)
    else:
        page.evaluate("() => poll()")
    page.wait_for_timeout(120)


# ======================================================================
# A. Sticky status card & confirm alert button
# ======================================================================
@pytest.mark.parametrize("width,height", [(1440, 900), (1280, 720), (390, 844)])
def test_a_confirm_button_visible_and_sticky(console_page, width, height):
    page = console_page
    _open_demo(page, query=f"cam={DEMO_RED_CAM}", viewport=(width, height))
    page.wait_for_selector("#d-ack")

    # Only one confirm button exists in DOM
    assert page.locator("#d-ack").count() == 1

    # Visible without scrolling & hit by elementFromPoint at center
    hit = element_center_hits(page, "#d-ack")
    assert hit["exists"], "confirm button #d-ack missing"
    assert hit["inView"], f"#d-ack not fully in viewport at {width}x{height}: {hit}"
    assert hit["hitsSelf"], f"#d-ack obscured at {width}x{height}: {hit}"

    # Sticky header must not occupy more than half of .detail-body height
    ratios = page.evaluate(
        """() => {
            const db = document.querySelector('#detail');
            const st = document.querySelector('#d-sticky');
            return {
                hasSticky: !!st,
                stickyH: st ? st.getBoundingClientRect().height : 9999,
                detailH: db ? db.getBoundingClientRect().height : 1,
                statusText: document.querySelector('#d-status')?.innerText || '',
            };
        }"""
    )
    assert ratios["hasSticky"], "missing #d-sticky wrapper for status card and primary actions"
    assert ratios["stickyH"] <= ratios["detailH"] * 0.5, (
        f"sticky area too tall at {width}x{height}: {ratios['stickyH']} > 50% of {ratios['detailH']}"
    )
    assert "事件於" in ratios["statusText"]
    assert "鎖定至" in ratios["statusText"]
    assert "偵測到土石流" in ratios["statusText"]

    # Scroll detail panel to the very bottom: #d-ack must remain visible and clickable
    page.evaluate(
        """() => {
            const db = document.querySelector('#detail');
            db.scrollTop = db.scrollHeight;
        }"""
    )
    page.wait_for_timeout(80)
    hit_bottom = element_center_hits(page, "#d-ack")
    assert hit_bottom["inView"], f"#d-ack scrolled out of view at {width}x{height}: {hit_bottom}"
    assert hit_bottom["hitsSelf"], f"#d-ack obscured after scroll at {width}x{height}: {hit_bottom}"


# ======================================================================
# B. Alert sound prompt, persistent red toasts, overflow, live regions
# ======================================================================
def test_b_sound_prompt_three_states_and_demo(console_page):
    page = console_page
    # 1) Demo mode must NOT show sound bar
    _open_demo(page)
    assert page.locator("#sound-bar").count() == 0 or not page.locator("#sound-bar").is_visible()

    # 2) Non-demo, sound off -> show prompt bar; click "本次保持靜音" -> sessionStorage + bell "靜音"
    cams = make_fictional_fleet()[:2]
    mock = LiveMock(cams, {c["攝影機名稱"]: make_status("green") for c in cams})
    _open_live(page, mock, use_clock=True)
    bar = page.locator("#sound-bar")
    assert bar.is_visible(), "non-demo with sound off must show #sound-bar"
    assert "警報音效未開啟" in bar.inner_text()
    bar.get_by_role("button", name="本次保持靜音").click()
    assert not bar.is_visible()
    assert page.evaluate("() => sessionStorage.getItem('dfm.soundMutedSession')") == "1"
    assert "靜音" in page.locator("#btn-sound").inner_text()
    # Must NOT have modified saved localStorage sound setting
    saved = page.evaluate("() => JSON.parse(localStorage.getItem('dfm.console.v1') || '{}')")
    assert not saved.get("sound", False)

    # Reload in same tab -> stays muted for this session
    page.reload()
    page.wait_for_selector("#queue .sec-head, #queue .q-row")
    assert not page.locator("#sound-bar").is_visible()
    assert "靜音" in page.locator("#btn-sound").inner_text()

    # 3) Non-demo, user opens sound prompt -> enables sound
    page.evaluate("() => sessionStorage.clear()")
    page.reload()
    page.wait_for_selector("#queue .sec-head, #queue .q-row")
    assert page.locator("#sound-bar").is_visible()
    page.locator("#sound-bar").get_by_role("button", name="開啟音效").click()
    saved2 = page.evaluate("() => JSON.parse(localStorage.getItem('dfm.console.v1') || '{}')")
    assert saved2.get("sound") is True

    # 4) Reload with sound=true in localStorage (AudioContext locked by autoplay policy) -> shows "點一下啟用音效"
    page.reload()
    page.wait_for_selector("#queue .sec-head, #queue .q-row")
    assert page.locator("#sound-bar").is_visible(), "saved sound=true with locked audio must prompt unlock"
    assert "點一下啟用音效" in page.locator("#sound-bar").inner_text()
    # Saved setting must remain true
    saved3 = page.evaluate("() => JSON.parse(localStorage.getItem('dfm.console.v1') || '{}')")
    assert saved3.get("sound") is True


def test_b_red_toast_persists_and_yellow_expires(console_page):
    page = console_page
    cams = make_fictional_fleet()[:3]
    status = {c["攝影機名稱"]: make_status("green") for c in cams}
    mock = LiveMock(cams, status)
    _open_live(page, mock, use_clock=True)

    # Live regions must exist at initial load
    assert page.locator("#live-red[aria-live='assertive']").count() == 1
    assert page.locator("#live-yellow[aria-live='polite']").count() == 1

    # Escalate cam 1 -> red, cam 2 -> yellow
    c1, c2 = cams[0]["攝影機名稱"], cams[1]["攝影機名稱"]
    mock.status[c1] = make_status("red", ts_offset=5, red_since_offset=5, red_hold_offset=86405, red_reason="debris_flow")
    mock.status[c2] = make_status("yellow", ts_offset=5, yellow_reason="muddy_dominant")
    _trigger_poll(page, use_clock=True)

    assert page.locator("#toasts .toast").count() == 2
    live_red_text = page.locator("#live-red").text_content() or ""
    assert "紅燈" in live_red_text and c1 in live_red_text and "偵測到土石流" in live_red_text

    live_yellow_text = page.locator("#live-yellow").text_content() or ""
    assert "黃燈" in live_yellow_text and c2 in live_yellow_text and "濁水佔優勢" in live_yellow_text

    # Polling again must NOT duplicate toast or re-announce in live region
    red_nodes_before = page.locator("#live-red > *").count()
    _trigger_poll(page, use_clock=True)
    assert page.locator("#toasts .toast").count() == 2
    assert page.locator("#live-red > *").count() == red_nodes_before

    # Advance 16 seconds: yellow expires, red stays!
    page.clock.run_for(16500)
    assert page.locator("#toasts .toast.lv-yellow").count() == 0
    assert page.locator("#toasts .toast.lv-red").count() == 1

    # Clicking red toast selects station, toast remains until handled
    page.locator("#toasts .toast.lv-red").click()
    page.wait_for_selector("#d-name, .d-name")
    assert c1 in (page.locator(".d-name").text_content() or "")
    assert page.locator("#toasts .toast.lv-red").count() == 1

    # Ack red station via mock -> toast disappears
    mock.acks[c1] = {
        "action": "ack",
        "by": "值班員",
        "reason": "reported",
        "reasonText": "",
        "eventKey": mock.status[c1]["redSince"],
    }
    _trigger_poll(page, use_clock=True)
    assert page.locator("#toasts .toast.lv-red").count() == 0


def test_b_six_reds_overflow_backfill_and_no_overlap(console_page):
    page = console_page
    cams = make_fictional_fleet()  # 8 stations
    mock = LiveMock(cams, {c["攝影機名稱"]: make_status("green") for c in cams})
    _open_live(page, mock, viewport=(1440, 900))

    # Select first station so #d-ack is visible
    page.locator("#queue .q-row").first.click() if page.locator("#queue .q-row").count() else None
    # Escalate 6 stations to red simultaneously
    for i in range(6):
        name = cams[i]["攝影機名稱"]
        mock.status[name] = make_status(
            "red",
            ts_offset=5,
            red_since_offset=10 + i,
            red_hold_offset=86410 + i,
            red_reason="debris_flow",
        )
    # Wait for queue to show rows after escalation
    _trigger_poll(page)
    page.wait_for_selector("#queue .q-row")

    assert page.locator("#toasts .toast.lv-red").count() == 4
    more = page.locator("#toasts .toast-more")
    assert more.is_visible()
    assert "另有 2 站警報" in more.inner_text()

    # Verify no overlap with #d-ack, #q-search, and topbar across all 3 viewports
    for w, h in [(1440, 900), (1280, 720), (390, 844)]:
        page.set_viewport_size({"width": w, "height": h})
        page.wait_for_timeout(120)
        if w <= 1100:
            # Check mobile toast container does not exceed 1/3 screen height
            th = page.evaluate("() => document.querySelector('#toasts').getBoundingClientRect().height")
            assert th <= h / 3, f"mobile toast height {th} > {h/3:.1f}"
            page.locator(".mtab[data-mtab='queue']").click()
            page.wait_for_timeout(60)
            assert element_center_hits(page, "#q-search")["hitsSelf"], f"#q-search obscured at {w}x{h}"
            page.locator(".mtab[data-mtab='detail']").click()
            page.wait_for_timeout(60)
            assert element_center_hits(page, "#d-ack")["hitsSelf"], f"#d-ack obscured at {w}x{h}"
        else:
            page.locator("#queue .q-row").first.click()
            page.wait_for_timeout(60)
            assert element_center_hits(page, "#d-ack")["hitsSelf"], f"#d-ack obscured by toasts at {w}x{h}"
            assert element_center_hits(page, "#q-search")["hitsSelf"], f"#q-search obscured by toasts at {w}x{h}"
        assert element_center_hits(page, "header.topbar")["hitsSelf"], f"topbar obscured at {w}x{h}"

    # Back to desktop, click "另有 2 站警報" -> applies red filter & scrolls queue to top
    page.set_viewport_size({"width": 1440, "height": 900})
    page.evaluate("() => { document.querySelector('#queue').scrollTop = 200; }")
    more.click()
    assert page.locator(".kpi.red").get_attribute("aria-pressed") == "true"
    assert page.evaluate("() => document.querySelector('#queue').scrollTop") == 0

    # Ack one currently shown toast station -> backfills so overflow becomes 1
    shown_name = page.locator("#toasts .toast.lv-red").first.get_attribute("data-cam")
    assert shown_name
    mock.acks[shown_name] = {
        "action": "ack",
        "by": "值班員",
        "reason": "reported",
        "reasonText": "",
        "eventKey": mock.status[shown_name]["redSince"],
    }
    _trigger_poll(page)
    assert page.locator("#toasts .toast.lv-red").count() == 4
    assert "另有 1 站警報" in page.locator("#toasts .toast-more").inner_text()


# ======================================================================
# C. Keyboard accessibility, focus preservation, native <dialog>, guards
# ======================================================================
def test_c_semantic_buttons_aria_and_map_tab_order(console_page):
    page = console_page
    _open_demo(page)

    info = page.evaluate(
        """() => {
            const rows = [...document.querySelectorAll('#queue .q-row')];
            const secs = [...document.querySelectorAll('#queue .sec-head')];
            const evs = [...document.querySelectorAll('#feed-body .ev')];
            const nested = [...document.querySelectorAll('button button')];
            return {
                rowsAllBtn: rows.length > 0 && rows.every(r => r.tagName === 'BUTTON' && r.type === 'button'),
                secsAllBtn: secs.length > 0 && secs.every(s => s.tagName === 'BUTTON' && s.type === 'button' && s.hasAttribute('aria-expanded')),
                evsAllBtn: evs.length > 0 && evs.every(e => e.tagName === 'BUTTON' && e.type === 'button'),
                nestedCount: nested.length,
                switches: ['sw-raw', 'sw-sound', 'sw-notify'].map(id => {
                    const el = document.getElementById(id);
                    return el ? { role: el.getAttribute('role'), checked: el.getAttribute('aria-checked'), label: el.getAttribute('aria-label') || '' } : null;
                }),
                activeTabSelected: document.querySelector('.tab.active')?.getAttribute('aria-selected'),
                rowLabel: rows[0]?.getAttribute('aria-label') || '',
            };
        }"""
    )
    assert info["rowsAllBtn"], "all .q-row must be <button type='button'>"
    assert info["secsAllBtn"], "all .sec-head must be <button type='button'> with aria-expanded"
    assert info["evsAllBtn"], "all .ev must be <button type='button'>"
    assert info["nestedCount"] == 0, "must not have nested <button>"
    for sw in info["switches"]:
        assert sw and sw["role"] == "switch" and sw["checked"] in ("true", "false") and sw["label"]
    assert info["activeTabSelected"] == "true"
    assert "紅燈" in info["rowLabel"] and DEMO_RED_CAM in info["rowLabel"]

    # Clicking a row sets aria-current="true"
    first_row = page.locator("#queue .q-row").first
    first_row.click()
    assert first_row.get_attribute("aria-current") == "true"

    # Tabbing through the page must NEVER focus map markers, stream paths, or pulse decorations
    focused_in_map_bad = []
    map_tools_focused = False
    for _ in range(45):
        page.keyboard.press("Tab")
        cur = page.evaluate(
            """() => {
                const el = document.activeElement;
                if (!el) return null;
                return {
                    tag: el.tagName,
                    id: el.id || '',
                    cls: String(el.className?.baseVal ?? el.className ?? ''),
                    inMapWrap: !!el.closest('.map-wrap'),
                    inMapLayer: !!el.closest('.map-layer'),
                    inTools: !!el.closest('.map-tools'),
                };
            }"""
        )
        if not cur:
            continue
        if cur["inTools"]:
            map_tools_focused = True
        if cur["inMapLayer"]:
            focused_in_map_bad.append(cur)
    assert not focused_in_map_bad, f"Focus entered map layer decorations/markers: {focused_in_map_bad}"
    assert map_tools_focused, "Map tool buttons must remain keyboard focusable"


def test_c_keyboard_only_ack_flow_and_dialog(console_page):
    page = console_page
    cams = make_fictional_fleet()[:3]
    c1, c2 = cams[0]["攝影機名稱"], cams[1]["攝影機名稱"]
    mock = LiveMock(
        cams,
        {
            c1: make_status("red", red_since_offset=-60, red_hold_offset=86340, red_reason="debris_flow"),
            c2: make_status("yellow", yellow_reason="muddy_dominant"),
            cams[2]["攝影機名稱"]: make_status("green"),
        },
    )
    mock.ack_delay_ms = 250
    _open_live(
        page,
        mock,
        init_script="sessionStorage.setItem('ackApiKey', 'test-key');",
        use_clock=True,
    )

    # Dismiss sound bar or mute via keyboard
    page.keyboard.press("Tab")  # first focusable
    # Use Tab until we reach the red station row in queue
    reached_red = False
    for _ in range(40):
        cur = page.evaluate(
            """() => ({
                cls: String(document.activeElement?.className || ''),
                cam: document.activeElement?.dataset?.cam || '',
            })"""
        )
        if "q-row" in cur["cls"] and cur["cam"] == c1:
            reached_red = True
            break
        page.keyboard.press("Tab")
    assert reached_red, "Could not reach red station row via Tab"

    page.keyboard.press("Enter")
    page.wait_for_selector("#d-ack")

    # Open ack dialog via keyboard shortcut 'a' (or focus #d-ack and Enter)
    page.locator("#d-ack").focus()
    page.keyboard.press("Enter")

    dlg = page.locator("dialog#ack-dialog")
    assert dlg.count() == 1, "ack sheet must be a native <dialog id='ack-dialog'>"
    assert page.evaluate("() => document.querySelector('#ack-dialog').open === true")
    assert page.evaluate("() => document.querySelector('#ack-dialog').matches(':modal')")

    # Focus stays trapped inside dialog even after 20 Tabs
    for _ in range(20):
        page.keyboard.press("Tab")
        inside = page.evaluate("() => document.querySelector('#ack-dialog').contains(document.activeElement)")
        assert inside, "Tab focus escaped outside modal dialog"

    # Global shortcuts j / a / f must NOT act while dialog is open
    page.keyboard.press("j")
    page.keyboard.press("f")
    assert c1 in (page.locator(".d-name").text_content() or "")
    assert page.evaluate("() => !!document.fullscreenElement") is False

    # Type operator name, trigger a poll changing station status -> input & target must stay intact
    by_input = page.locator("#ack-by")
    by_input.focus()
    page.keyboard.type("王小明")
    orig_event_key = mock.status[c1]["redSince"]
    mock.status[c1] = make_status("green", ts_offset=10)
    _trigger_poll(page, use_clock=True)
    assert by_input.input_value() == "王小明"

    # Escape closes dialog; opener #d-ack is disabled after downgrade to green
    page.keyboard.press("Escape")
    assert page.evaluate("() => document.querySelector('#ack-dialog').open === false")

    # When station stays red, Escape restores focus directly to #d-ack
    mock.status[c1] = make_status("red", ts_offset=12, red_since_offset=-60, red_hold_offset=86340, red_reason="debris_flow")
    _trigger_poll(page, use_clock=True)
    page.locator("#d-ack").focus()
    page.keyboard.press("Enter")
    page.keyboard.press("Escape")
    assert page.evaluate("() => document.activeElement?.id") == "d-ack"

    # When opener becomes disabled while dialog is open and row is visible, focus falls back to the station row
    page.locator("#queue .sec-head.s-green").click()
    page.locator("#d-ack").focus()
    page.keyboard.press("Enter")
    mock.status[c1] = make_status("green", ts_offset=14)
    _trigger_poll(page, use_clock=True)
    page.keyboard.press("Escape")
    assert page.evaluate("() => document.activeElement?.dataset?.cam") == c1

    # Revert c1 back to red to test full keyboard submit & duplicate submit guard
    mock.status[c1] = make_status("red", ts_offset=15, red_since_offset=-60, red_hold_offset=86340, red_reason="debris_flow")
    _trigger_poll(page, use_clock=True)
    page.wait_for_selector("#queue .q-row")
    page.locator("#d-ack").focus()
    page.keyboard.press("Enter")
    page.locator("#ack-by").fill("陳值班")
    # Pick first reason via keyboard (Tab to .reason then Enter)
    page.locator("#ack-reasons .reason").first.focus()
    page.keyboard.press("Enter")
    # Submit twice rapidly -> only 1 POST sent
    ok_btn = page.locator("#ack-ok")
    ok_btn.focus()
    page.keyboard.press("Enter")
    page.keyboard.press("Enter")
    page.wait_for_function("() => !document.querySelector('#ack-dialog').open")
    assert len(mock.ack_posts) == 1
    post = mock.ack_posts[0]
    assert post["camera"] == c1
    assert post["action"] == "ack"
    assert post["by"] == "陳值班"
    assert post["eventKey"] == orig_event_key
    assert post["reason"] == "fp_noise"

    # Focus lands on the row, not on the instant "取消處置" button: another Enter is harmless
    assert page.evaluate("() => document.activeElement?.dataset?.cam") == c1
    page.keyboard.press("Enter")
    page.wait_for_timeout(100)
    assert len(mock.ack_posts) == 1

    # Ctrl+F must NOT trigger fullscreen
    # (count button activations: requestFullscreen settles too late to assert on)
    page.evaluate(
        """() => {
            window.__fullClicks = 0;
            document.querySelector('#btn-full').onclick = () => { window.__fullClicks++; };
        }"""
    )
    page.keyboard.press("Control+f")
    assert page.evaluate("() => window.__fullClicks") == 0
    page.keyboard.press("f")
    assert page.evaluate("() => window.__fullClicks") == 1

    # Settings popover Escape closes and returns focus to #btn-settings
    page.locator("#btn-settings").click()
    assert page.locator("#settings").is_visible()
    page.keyboard.press("Escape")
    assert not page.locator("#settings").is_visible()
    assert page.evaluate("() => document.activeElement?.id") == "btn-settings"


def test_c_focus_preserved_on_poll_reorder(console_page):
    page = console_page
    cams = make_fictional_fleet()[:4]
    c_red = cams[0]["攝影機名稱"]
    c_mov = cams[1]["攝影機名稱"]
    mock = LiveMock(
        cams,
        {
            c_red: make_status("red", red_since_offset=-60, red_hold_offset=86340, red_reason="debris_flow"),
            c_mov: make_status("yellow", yellow_reason="muddy_dominant"),
            cams[2]["攝影機名稱"]: make_status("yellow", yellow_reason="muddy_dominant"),
            cams[3]["攝影機名稱"]: make_status("green"),
        },
    )
    _open_live(page, mock, use_clock=True)

    row_loc = page.locator(f"#queue .q-row[data-cam='{c_mov}']")
    assert row_loc.count() == 1, "queue rows need data-cam attribute"
    row_loc.focus()
    assert page.evaluate("() => document.activeElement?.dataset?.cam") == c_mov

    # Escalate focused yellow station to red -> moves to red section!
    mock.status[c_mov] = make_status(
        "red",
        ts_offset=10,
        red_since_offset=10,
        red_hold_offset=86410,
        red_reason="debris_flow",
    )
    # Wait for queue to show rows after escalation
    _trigger_poll(page)
    page.wait_for_selector("#queue .q-row")

    assert page.evaluate("() => document.activeElement?.dataset?.cam") == c_mov, (
        "Focus must follow the station row when it reorders across sections"
    )


# ======================================================================
# D. Offline / fetch-fail display (non-red gray, red stays red)
# ======================================================================
def test_d_offline_display_gray_non_red_and_red_stays_red(console_page):
    page = console_page
    cams = make_fictional_fleet()[:5]
    c_g_nd = cams[0]["攝影機名稱"]    # green + nodata 33 min
    c_g_fl = cams[1]["攝影機名稱"]    # green + fail
    c_y_nd = cams[2]["攝影機名稱"]    # yellow + nodata 33 min
    c_r_nd = cams[3]["攝影機名稱"]    # red + nodata 33 min (must stay RED!)
    c_g_sl = cams[4]["攝影機名稱"]    # green + slow (must stay GREEN!)

    mock = LiveMock(
        cams,
        {
            c_g_nd: make_status("green", ts_offset=-1980, beat=10),
            c_g_fl: make_status("green", ts_offset=-10, beat=10),
            c_y_nd: make_status("yellow", ts_offset=-1980, beat=10, yellow_reason="muddy_dominant"),
            c_r_nd: make_status("red", ts_offset=-1980, beat=10, red_since_offset=-2000, red_hold_offset=84400, red_reason="debris_flow"),
            c_g_sl: make_status("green", ts_offset=-75, beat=10),
        },
    )
    mock.failures = {
        c_g_fl: {"ts": "2027-01-01T12:05:00+08:00", "event": "download_fail"}
    }
    _open_live(page, mock, use_clock=True)

    # KPI counts remain unchanged
    assert page.locator("#kpi-red").inner_text().strip() == "1"
    assert page.locator("#kpi-offline").inner_text().strip() == "3"
    assert page.locator("#kpi-yellow").inner_text().strip() == "0"
    assert page.locator("#kpi-green").inner_text().strip() == "1"

    # Green nodata row is gray, primary badge says 無回報, text shows 最後燈號：綠燈，33 分前
    g_nd_row = page.locator(f"#queue .q-row[data-cam='{c_g_nd}']")
    assert "a-offline" in (g_nd_row.get_attribute("class") or "")
    assert "a-green" not in (g_nd_row.get_attribute("class") or "")
    assert g_nd_row.locator(".badge.green").count() == 0
    assert "無回報" in g_nd_row.locator(".badge").first.inner_text()
    assert "最後燈號：綠燈" in g_nd_row.inner_text()
    assert "33 分前" in g_nd_row.inner_text()

    # Green fail row is gray with 影像抓取失敗
    g_fl_row = page.locator(f"#queue .q-row[data-cam='{c_g_fl}']")
    assert "a-offline" in (g_fl_row.get_attribute("class") or "")
    assert g_fl_row.locator(".badge.green").count() == 0
    assert "影像抓取失敗" in g_fl_row.locator(".badge").first.inner_text()

    # Yellow nodata row is gray with NO yellow badge
    y_nd_row = page.locator(f"#queue .q-row[data-cam='{c_y_nd}']")
    assert "a-offline" in (y_nd_row.get_attribute("class") or "")
    assert y_nd_row.locator(".badge.yellow").count() == 0
    assert "最後燈號：黃燈" in y_nd_row.inner_text()

    # Red nodata row stays RED and clearly shows 無回報
    r_nd_row = page.locator(f"#queue .q-row[data-cam='{c_r_nd}']")
    assert "a-red" in (r_nd_row.get_attribute("class") or "")
    assert r_nd_row.locator(".badge.red").count() == 1
    assert "無回報" in r_nd_row.inner_text()

    # Detail status card for green nodata is gray; for red nodata stays red
    g_nd_row.click()
    assert "a-offline" in (page.locator("#d-status").get_attribute("class") or "")
    assert "最後燈號：綠燈" in page.locator("#d-status").inner_text()
    r_nd_row.click()
    assert "a-red" in (page.locator("#d-status").get_attribute("class") or "")
    assert "無回報" in page.locator("#d-status").inner_text()

    # SVG map markers: non-red offline is gray (#9aa8bc), red offline stays red (#ff6b6d)
    marker_colors = page.evaluate(
        """(names) => {
            const out = {};
            for (const g of document.querySelectorAll('#map-svg .map-marker')) {
                const t = g.querySelector('title')?.textContent || '';
                const c = g.querySelector('circle:not(.map-pulse)');
                for (const n of names) {
                    if (t.startsWith(n)) out[n] = c?.getAttribute('fill') || '';
                }
            }
            return out;
        }""",
        [c_g_nd, c_y_nd, c_r_nd],
    )
    assert marker_colors.get(c_g_nd) == "#9aa8bc", marker_colors
    assert marker_colors.get(c_y_nd) == "#9aa8bc", marker_colors
    assert marker_colors.get(c_r_nd) == "#ff6b6d", f"red offline marker must stay red: {marker_colors}"

    # Wall view: non-red offline tile is gray, red offline tile stays red
    page.locator(".tab[data-mode='wall']").click()
    page.wait_for_selector("#wall .tile")
    assert "a-offline" in (page.locator(f"#wall .tile[data-cam='{c_g_nd}']").get_attribute("class") or "")
    assert "a-red" in (page.locator(f"#wall .tile[data-cam='{c_r_nd}']").get_attribute("class") or "")

    # Slow station keeps original green display (expand green section if collapsed)
    page.locator(".tab[data-mode='console']").click()
    green_head = page.locator("#queue .sec-head.s-green")
    if green_head.get_attribute("aria-expanded") == "false":
        green_head.click()
    s_row = page.locator(f"#queue .q-row[data-cam='{c_g_sl}']")
    assert "a-green" in (s_row.get_attribute("class") or "")
    assert "回報變慢" in s_row.inner_text()


def test_b_second_yellow_episode_is_announced_again(console_page):
    page = console_page
    cams = make_fictional_fleet()[:2]
    cam = cams[0]["攝影機名稱"]
    mock = LiveMock(cams, {c["攝影機名稱"]: make_status("green") for c in cams})
    _open_live(page, mock, use_clock=True)

    for episode in (1, 2):
        mock.status[cam] = make_status("yellow", ts_offset=episode * 10, yellow_reason="muddy_dominant")
        _trigger_poll(page, use_clock=True)
        assert page.locator("#toasts .toast.lv-yellow").count() == 1
        assert page.locator("#live-yellow > *").count() == episode
        mock.status[cam] = make_status("green", ts_offset=episode * 10 + 5)
        _trigger_poll(page, use_clock=True)
        assert page.locator("#toasts .toast").count() == 0


def test_c_late_ack_reply_leaves_newer_dialog_alone(console_page):
    page = console_page
    cams = make_fictional_fleet()[:2]
    c1, c2 = (c["攝影機名稱"] for c in cams)
    red = {"red_since_offset": -60, "red_hold_offset": 86340, "red_reason": "debris_flow"}
    mock = LiveMock(cams, {c1: make_status("red", **red), c2: make_status("red", **red)})
    _open_live(page, mock, init_script="sessionStorage.setItem('ackApiKey', 'test-key');")

    # Hold the first POST open in the page until the test releases it
    page.evaluate(
        """() => {
            const real = window.fetch;
            window.fetch = async (url, opts) => {
                if (opts && opts.method === 'POST') await new Promise(r => { window.__release = r; });
                return real(url, opts);
            };
        }"""
    )
    page.locator(f"#queue .q-row[data-cam='{c1}']").click()
    page.locator("#d-ack").click()
    page.locator("#ack-by").fill("陳值班")
    page.locator("#ack-reasons .reason").first.click()
    page.locator("#ack-ok").click()
    page.wait_for_function("() => !!window.__release")
    page.keyboard.press("Escape")

    page.locator(f"#queue .q-row[data-cam='{c2}']").click()
    page.locator("#d-ack").click()
    page.evaluate("() => window.__release()")
    page.wait_for_function(
        "cam => S.viewByName.get(cam).acked", arg=c1
    )
    page.wait_for_timeout(100)
    assert page.evaluate("() => document.querySelector('#ack-dialog').open")
    assert c2 in page.locator("#ack-cam").inner_text()
    assert page.locator("#ack-ok").is_enabled()
    assert [p["camera"] for p in mock.ack_posts] == [c1]


# ======================================================================
# Mobile: picking a station while the online (Leaflet) map is hidden
# ======================================================================
@pytest.mark.parametrize("base", ["emap", "photo2"])
def test_mobile_row_tap_opens_detail_with_online_map(console_page, base):
    page = console_page
    page.set_viewport_size({"width": 390, "height": 844})
    # Serve one local image for every tile so the online map runs without the network
    tile = REPO_ROOT / "saved_images" / "demo" / "demo_green.jpg"
    page.route("https://wmts.nlsc.gov.tw/**", lambda r: r.fulfill(path=tile, content_type="image/jpeg"))
    page.goto(f"{page._base_url}/web_gis/console.html?demo=1&base={base}")
    page.wait_for_function("() => mapState.engine === 'leaflet' && !!mapState.lmap")
    page.wait_for_selector("#queue .q-row")

    def tab(name):
        page.locator(f".mtab[data-mtab='{name}']").click()
        page.wait_for_timeout(150)  # setMobileTab resizes the map after 60 ms

    def center_offset():
        """Distance in px between the selected station and the middle of the visible map."""
        return page.evaluate(
            """() => {
                const m = S.byName.get(S.selected), map = mapState.lmap;
                return map.latLngToContainerPoint([m.lat, m.lon]).distanceTo(map.getSize().divideBy(2));
            }"""
        )

    # Map tab never opened: its container is 0 x 0
    page.locator("#queue .q-row.a-red").first.click()
    assert page.locator("#app").get_attribute("data-mtab") == "detail"
    assert DEMO_RED_CAM in (page.locator(".d-name").text_content() or "")
    hit = element_center_hits(page, "#d-ack")
    assert hit["inView"] and hit["hitsSelf"], hit

    # The map still works afterwards, and follows a station picked while it is hidden
    tab("map")
    assert page.locator(".leaflet-tile-loaded").count() > 0
    tab("queue")
    page.locator("#queue .q-row.a-yellow").first.click()
    assert page.locator("#app").get_attribute("data-mtab") == "detail"
    page.wait_for_timeout(500)  # flyTo lasts 350 ms
    tab("map")
    assert center_offset() < 5
    assert page.evaluate("() => mapState.engine") == "leaflet", "must not have fallen back to the offline map"
