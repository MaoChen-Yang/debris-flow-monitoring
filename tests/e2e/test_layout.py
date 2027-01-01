"""E2E layout, visual-invariant, contrast, and label-collision tests for the map-first console."""
from __future__ import annotations

import pytest

from conftest import REPO_ROOT
from helpers import FIXED_BASE, LiveMock, element_center_hits, make_camera, make_fictional_fleet, make_status

DEMO_RED_CAM = "示範溪中游觀測站"
DEMO_OFFLINE_CAM = "測試坪邊坡攝影機"


def _serve_local_tiles(page) -> None:
    tile = REPO_ROOT / "saved_images" / "demo" / "demo_green.jpg"
    page.route("https://wmts.nlsc.gov.tw/**", lambda r: r.fulfill(path=tile, content_type="image/jpeg"))


def _open_demo(page, *, query: str = "", viewport: tuple[int, int] = (1440, 900)):
    page.set_viewport_size({"width": viewport[0], "height": viewport[1]})
    suffix = "&" + query if query else ""
    page.goto(f"{page._base_url}/web_gis/console.html?demo=1{suffix}")
    page.wait_for_selector("#queue .q-row")
    page.wait_for_timeout(180)


def _check_topbar_and_overflow(page, width: int, height: int) -> None:
    res = page.evaluate(
        """() => {
            const docOverflow = document.documentElement.scrollWidth > document.documentElement.clientWidth + 1;
            const bodyOverflow = document.body.scrollWidth > document.body.clientWidth + 1;
            const header = document.querySelector('header.topbar');
            const hRect = header.getBoundingClientRect();
            const items = [...header.querySelectorAll('.brand, .kpi, .conn, .tabs, .head-actions button, .more-btn')]
                .filter(el => {
                    const st = getComputedStyle(el);
                    if (st.display === 'none' || st.visibility === 'hidden') return false;
                    const r = el.getBoundingClientRect();
                    return r.width > 0 && r.height > 0;
                })
                .filter(el => {
                    // Skip children whose parent is already tracked as a single block
                    return !(el.closest('.tabs') && !el.classList.contains('tabs'));
                });
            const overlaps = [];
            for (let i = 0; i < items.length; i++) {
                const a = items[i].getBoundingClientRect();
                for (let j = i + 1; j < items.length; j++) {
                    if (items[i].contains(items[j]) || items[j].contains(items[i])) continue;
                    const b = items[j].getBoundingClientRect();
                    const ox = Math.min(a.right, b.right) - Math.max(a.left, b.left);
                    const oy = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
                    if (ox > 1 && oy > 1) {
                        overlaps.push([items[i].className, items[j].className, ox, oy]);
                    }
                }
            }
            const outOfHeader = items
                .filter(el => {
                    const r = el.getBoundingClientRect();
                    return r.right > hRect.right + 1 || r.left < hRect.left - 1;
                })
                .map(el => el.className);
            return { docOverflow, bodyOverflow, overlaps, outOfHeader };
        }"""
    )
    assert not res["docOverflow"] and not res["bodyOverflow"], f"Horizontal overflow at {width}x{height}: {res}"
    assert res["overlaps"] == [], f"Topbar overlaps at {width}x{height}: {res['overlaps']}"
    assert res["outOfHeader"] == [], f"Topbar clipping at {width}x{height}: {res['outOfHeader']}"


@pytest.mark.parametrize(
    "width,height",
    [(1440, 900), (1280, 800), (1024, 768), (768, 1024), (390, 844)],
)
def test_responsive_topbar_no_overflow_and_confirm_visible(console_page, width, height):
    page = console_page
    _open_demo(page, query="base=svg", viewport=(width, height))
    _check_topbar_and_overflow(page, width, height)

    if width <= 640:
        assert page.locator("#app").get_attribute("data-mtab") == "queue"
        page.locator(".mtab[data-mtab='detail']").click()
        page.wait_for_timeout(120)

    hit = element_center_hits(page, "#d-ack")
    assert hit["exists"], f"#d-ack missing at {width}x{height}"
    assert hit["inView"], f"#d-ack not in view at {width}x{height}: {hit}"
    assert hit["hitsSelf"], f"#d-ack obscured at {width}x{height}: {hit}"

    if width < 1100:
        too_small = page.evaluate(
            """() => {
                const bad = [];
                document.querySelectorAll('header.topbar button, .mtabs button, #d-ack, #btn-abnormal, #btn-fit, #btn-streams').forEach(el => {
                    const st = getComputedStyle(el);
                    if (st.display === 'none' || st.visibility === 'hidden') return;
                    const r = el.getBoundingClientRect();
                    if (r.width === 0 || r.height === 0) return;
                    if (r.height < 43.5) bad.push({ id: el.id, cls: el.className, h: r.height });
                });
                return bad;
            }"""
        )
        assert too_small == [], f"Touch targets below 44px at {width}x{height}: {too_small}"


def _count_label_overlaps(page) -> dict:
    return page.evaluate(
        """() => {
            const labels = [...document.querySelectorAll('#label-layer .map-label')];
            const overlaps = [];
            for (let i = 0; i < labels.length; i++) {
                const a = labels[i].getBoundingClientRect();
                for (let j = i + 1; j < labels.length; j++) {
                    const b = labels[j].getBoundingClientRect();
                    const ox = Math.min(a.right, b.right) - Math.max(a.left, b.left);
                    const oy = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
                    if (ox > 0.5 && oy > 0.5) {
                        overlaps.push([labels[i].dataset.station, labels[j].dataset.station, ox, oy]);
                    }
                }
            }
            return { count: labels.length, overlaps };
        }"""
    )


@pytest.mark.parametrize("base", ["svg", "emap"])
@pytest.mark.parametrize("station_count", [12, 63])
def test_station_labels_zero_overlap(console_page, base, station_count):
    page = console_page
    if base == "emap":
        _serve_local_tiles(page)

    if station_count == 12:
        page.set_viewport_size({"width": 1440, "height": 900})
        page.goto(f"{page._base_url}/web_gis/console.html?demo=1&base={base}")
        page.wait_for_selector("#queue .q-row")
    else:
        cams = [
            make_camera(f"虛構站{i:02d}攝影機", lon=120.75 + (i % 9) * 0.045, lat=23.25 + (i // 9) * 0.09)
            for i in range(63)
        ]
        status = {
            c["攝影機名稱"]: (
                make_status("red", ts_offset=-5, red_since_offset=-60, red_hold_offset=86340, red_reason="debris_flow")
                if i == 0 else
                make_status("yellow", ts_offset=-10, yellow_reason="muddy_dominant")
                if i < 6 else
                make_status("green", ts_offset=-10)
            )
            for i, c in enumerate(cams)
        }
        mock = LiveMock(cams, status)
        page.clock.install(time=FIXED_BASE)
        mock.attach(page)
        page.set_viewport_size({"width": 1440, "height": 900})
        page.goto(f"{page._base_url}/web_gis/console.html?base={base}")
        page.wait_for_selector("#queue .q-row")

    page.wait_for_timeout(300)
    res = _count_label_overlaps(page)
    assert res["count"] >= 1, f"Expected visible station labels for {base}/{station_count}"
    assert res["overlaps"] == [], f"Label overlaps for {base}/{station_count}: {res['overlaps']}"


def test_initial_autoselect_most_urgent_and_poll_no_hijack(console_page):
    page = console_page
    cams = make_fictional_fleet()[:4]
    c_red, c_yel, c_ok1, c_ok2 = (c["攝影機名稱"] for c in cams)
    mock = LiveMock(
        cams,
        {
            c_red: make_status("red", ts_offset=-5, red_since_offset=-30, red_hold_offset=86370, red_reason="debris_flow"),
            c_yel: make_status("yellow", ts_offset=-5, yellow_reason="muddy_dominant"),
            c_ok1: make_status("green", ts_offset=-5),
            c_ok2: make_status("green", ts_offset=-5),
        },
    )
    page.clock.install(time=FIXED_BASE)
    mock.attach(page)
    page.set_viewport_size({"width": 1440, "height": 900})
    page.goto(f"{page._base_url}/web_gis/console.html?base=svg")
    page.wait_for_selector("#d-name, .d-name")

    # Initial load auto-selects the most urgent red station
    assert c_red in (page.locator(".d-name").text_content() or "")

    # User picks yellow station; polling with red still active must NOT steal selection or recenter map
    page.locator(f"#queue .q-row[data-cam='{c_yel}']").click()
    page.wait_for_timeout(120)
    assert c_yel in (page.locator(".d-name").text_content() or "")
    pos_before = page.evaluate("() => ({ cx: mapState.cx, cy: mapState.cy, zoom: mapState.zoom })")

    page.clock.run_for(6000)
    page.wait_for_timeout(150)
    assert c_yel in (page.locator(".d-name").text_content() or "")
    pos_after = page.evaluate("() => ({ cx: mapState.cx, cy: mapState.cy, zoom: mapState.zoom })")
    assert pos_after == pos_before


def test_all_normal_initial_shows_summary_not_blank(console_page):
    page = console_page
    cams = make_fictional_fleet()[:3]
    mock = LiveMock(cams, {c["攝影機名稱"]: make_status("green", ts_offset=-5) for c in cams})
    page.clock.install(time=FIXED_BASE)
    mock.attach(page)
    page.set_viewport_size({"width": 1440, "height": 900})
    page.goto(f"{page._base_url}/web_gis/console.html?base=svg")
    page.wait_for_selector("#detail .all-ok-card")
    assert "全部正常" in page.locator("#detail").inner_text()


def test_mobile_initial_tab_and_map_summary_to_detail(console_page):
    page = console_page
    _open_demo(page, query="base=svg", viewport=(390, 844))
    assert page.locator("#app").get_attribute("data-mtab") == "queue"
    page.locator(".mtab[data-mtab='map']").click()
    page.wait_for_timeout(180)
    summary = page.locator("#map-summary")
    assert summary.is_visible()
    assert DEMO_RED_CAM in summary.inner_text()
    summary.get_by_role("button", name="看詳情").click()
    page.wait_for_timeout(120)
    assert page.locator("#app").get_attribute("data-mtab") == "detail"
    assert DEMO_RED_CAM in (page.locator(".d-name").text_content() or "")


def test_offline_station_composition_shows_no_data_not_zero_percent(console_page):
    page = console_page
    _open_demo(page, query=f"base=svg&cam={DEMO_OFFLINE_CAM}", viewport=(1440, 900))
    page.wait_for_selector(".bars")
    props_text = page.evaluate(
        "() => [...document.querySelectorAll('[data-prop]')].map(el => el.textContent.trim())"
    )
    assert len(props_text) == 4
    assert all(t == "沒有資料" for t in props_text), props_text
    assert all("0%" not in t and "0.0%" not in t for t in props_text), props_text


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_theme_text_contrast_wcag_aa(console_page, theme):
    page = console_page
    _open_demo(page, query=f"base=svg&theme={theme}", viewport=(1440, 900))
    failures = page.evaluate(
        """() => {
            function parseRgb(str) {
                const m = str.match(/rgba?\\((\\d+),\\s*(\\d+),\\s*(\\d+)(?:,\\s*([\\d.]+))?\\)/);
                if (!m) return null;
                return { r: +m[1], g: +m[2], b: +m[3], a: m[4] == null ? 1 : +m[4] };
            }
            function blend(fg, bg) {
                const a = fg.a + bg.a * (1 - fg.a);
                if (a === 0) return { r: 255, g: 255, b: 255, a: 1 };
                return {
                    r: (fg.r * fg.a + bg.r * bg.a * (1 - fg.a)) / a,
                    g: (fg.g * fg.a + bg.g * bg.a * (1 - fg.a)) / a,
                    b: (fg.b * fg.a + bg.b * bg.a * (1 - fg.a)) / a,
                    a,
                };
            }
            function effectiveBg(el) {
                let cur = el;
                const layers = [];
                while (cur && cur.nodeType === 1) {
                    const bg = parseRgb(getComputedStyle(cur).backgroundColor);
                    if (bg && bg.a > 0) layers.push(bg);
                    if (bg && bg.a >= 0.999) break;
                    cur = cur.parentElement;
                }
                let base = { r: 255, g: 255, b: 255, a: 1 };
                for (let i = layers.length - 1; i >= 0; i--) base = blend(layers[i], base);
                return base;
            }
            function lum(c) {
                const ch = [c.r, c.g, c.b].map(v => {
                    const s = v / 255;
                    return s <= 0.03928 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4);
                });
                return 0.2126 * ch[0] + 0.7152 * ch[1] + 0.0722 * ch[2];
            }
            function ratio(a, b) {
                const la = lum(a), lb = lum(b);
                return (Math.max(la, lb) + 0.05) / (Math.min(la, lb) + 0.05);
            }
            const selectors = [
                'header.topbar .brand h1',
                '.kpi .k-num',
                '.q-row .q-name',
                '.d-sticky .d-name',
                '.d-sticky .s-lv',
                '#d-ack',
                '.bar-row .bar-lab',
                '.bar-row .bar-prop',
                '.demo-banner strong',
            ];
            const bad = [];
            for (const sel of selectors) {
                const el = document.querySelector(sel);
                if (!el) continue;
                const st = getComputedStyle(el);
                if (st.display === 'none' || st.visibility === 'hidden') continue;
                const fg = parseRgb(st.color);
                const bg = effectiveBg(el);
                if (!fg) continue;
                const r = ratio(blend(fg, bg), bg);
                if (r < 4.5) bad.push({ sel, ratio: Number(r.toFixed(2)), fg: st.color, bg });
            }
            return bad;
        }"""
    )
    assert failures == [], f"Contrast < 4.5:1 in {theme} theme: {failures}"


def test_failed_first_poll_does_not_burn_the_initial_selection(console_page):
    """Before any status arrives every station looks offline; none of them is 'most urgent'."""
    page = console_page
    cams = make_fictional_fleet()[:3]
    names = [c["攝影機名稱"] for c in cams]
    mock = LiveMock(
        cams,
        {
            names[0]: make_status("green", ts_offset=-5),
            names[1]: make_status("green", ts_offset=-5),
            names[2]: make_status("red", ts_offset=-5, red_since_offset=-30, red_hold_offset=86370, red_reason="debris_flow"),
        },
    )
    page.clock.install(time=FIXED_BASE)
    mock.attach(page)
    status_urls = ("**/api/status*", "**/camera_status.json*")
    for url in status_urls:
        page.route(url, lambda r: r.fulfill(status=500, body=""))
    page.set_viewport_size({"width": 1440, "height": 900})
    page.goto(f"{page._base_url}/web_gis/console.html?base=svg")
    page.wait_for_function("() => S.conn && !S.srcStatus.status.ok && S.view.length === 3")
    assert page.evaluate("() => S.selected") is None

    for url in status_urls:
        page.unroute(url)
    mock.attach(page)
    page.clock.run_for(12000)
    page.wait_for_selector(".d-name")
    assert names[2] in page.locator(".d-name").inner_text()


def test_selected_red_keeps_its_name_on_a_small_map(console_page):
    """The big signboard may not fit beside the map tools; the name must still show."""
    page = console_page
    _open_demo(page, query="base=svg", viewport=(768, 1024))
    page.evaluate(
        """() => { const r = S.view.find(v => v.name === S.selected);
                   const [x, y] = projXY(r.meta.lon, r.meta.lat);
                   mapState.cx = x; mapState.cy = y; applyMapViewBox();
                   // Leave room for a name tag but not for a signboard.
                   const box = document.createElement('div');
                   box.dataset.mapUi = '';
                   box.style.cssText = 'position:absolute;left:0;right:0;top:0;height:38%';
                   document.querySelector('#map-wrap').appendChild(box);
                   scheduleLabelLayout(); }"""
    )
    page.wait_for_timeout(200)
    label = page.locator(f"#label-layer [data-station='{DEMO_RED_CAM}']")
    assert label.count() == 1
    assert _count_label_overlaps(page)["overlaps"] == []


def test_map_label_keeps_keyboard_focus_across_relayout(console_page):
    page = console_page
    _open_demo(page, query="base=svg")
    label = page.locator(f"#label-layer [data-station='{DEMO_RED_CAM}']")
    label.focus()
    page.evaluate("() => { const v = S.view.find(v => v.name === S.selected); v.redAgeSec += 3600; v.ageSec += 3600; scheduleLabelLayout(); }")
    page.wait_for_timeout(120)
    assert page.evaluate("() => document.activeElement.dataset.station") == DEMO_RED_CAM


def test_offline_station_image_badge_is_not_live_green(console_page):
    page = console_page
    _open_demo(page, query=f"base=svg&cam={DEMO_OFFLINE_CAM}")
    badge = page.locator("#d-flv")
    assert "最後燈號" in badge.inner_text()
    assert "green" not in badge.get_attribute("class")


@pytest.mark.parametrize("width", [390, 700, 768, 1024, 1280, 1440])
def test_detail_sections_stay_inside_the_panel(console_page, width):
    page = console_page
    _open_demo(page, query="base=svg", viewport=(width, 900))
    if width <= 640:
        page.locator(".mtab[data-mtab='detail']").click()
        page.wait_for_timeout(120)
    cut = page.evaluate(
        """() => { const p = document.querySelector('#detail').getBoundingClientRect();
                   return [...document.querySelectorAll('.d-sec, .bar-row, .bar-track')]
                     .filter(e => { const r = e.getBoundingClientRect();
                                    return r.right > p.right + 1 || r.width < 90; }).map(e => e.className); }"""
    )
    assert cut == []


def test_labels_follow_the_map_when_a_status_strip_pushes_it_down(console_page):
    page = console_page
    _open_demo(page, query="base=svg")
    probe = """() => { const w = document.querySelector('#map-wrap').getBoundingClientRect();
                      const v = document.querySelector('#leader-svg').viewBox.baseVal;
                      return [Math.round(w.height), Math.round(v.height)]; }"""
    before = page.evaluate(probe)
    page.evaluate("() => { document.querySelector('#state-strip').classList.remove('hidden'); }")
    page.wait_for_timeout(250)
    after = page.evaluate(probe)
    assert after[0] < before[0]
    assert after[0] == after[1]


@pytest.mark.parametrize("age,label,state", [(60, "連線正常", "online"), (600, "資料稍舊", "online"), (2700, None, "stale")])
def test_old_data_is_never_reported_as_healthy(console_page, age, label, state):
    page = console_page
    cams = make_fictional_fleet()[:3]
    mock = LiveMock(cams, {c["攝影機名稱"]: make_status("green", ts_offset=-age, beat=600) for c in cams})
    page.clock.install(time=FIXED_BASE)
    mock.attach(page)
    page.goto(f"{page._base_url}/web_gis/console.html?base=svg")
    page.wait_for_function("() => S.lastGood")
    page.wait_for_timeout(150)
    assert page.evaluate("() => S.systemDown") is False
    assert page.locator("#conn").get_attribute("data-state") == state
    if label:
        assert label in page.locator("#conn").inner_text()
    else:
        assert page.locator("#state-strip").is_visible()
