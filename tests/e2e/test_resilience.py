"""E2E resilience tests covering validation, connection states, storm/debounce, zero-churn, and trend chart."""
from __future__ import annotations

import json

from helpers import FIXED_BASE, LiveMock, fmt_ts, make_camera, make_fictional_fleet, make_status


def _open_live(
    page,
    mock: LiveMock,
    *,
    query: str = "base=svg",
    init_script: str | None = None,
    use_clock: bool = True,
    viewport: tuple[int, int] = (1440, 900),
):
    page.set_viewport_size({"width": viewport[0], "height": viewport[1]})
    if init_script:
        page.add_init_script(init_script)
    if use_clock:
        page.clock.install(time=FIXED_BASE)
    mock.attach(page)
    page.goto(f"{page._base_url}/web_gis/console.html?{query}")
    page.wait_for_selector("#queue .sec-head, #queue .q-row, #state-strip:not(.hidden)")


def _tick_poll(page, ms: int = 5500):
    page.clock.run_for(ms)
    page.wait_for_timeout(120)


# ======================================================================
# 2. Data validation & XSS hygiene
# ======================================================================
def test_unknown_alert_values_shown_and_not_counted_green(console_page):
    page = console_page
    cams = make_fictional_fleet()[:4]
    c_red_cap, c_null, c_num, c_ok = (c["攝影機名稱"] for c in cams)
    status = {
        c_red_cap: make_status("green"),
        c_null: make_status("green"),
        c_num: make_status("green"),
        c_ok: make_status("green"),
    }
    status[c_red_cap]["alert"] = "RED"
    status[c_null]["alert"] = None
    status[c_num]["alert"] = 123
    mock = LiveMock(cams, status)
    _open_live(page, mock)

    assert page.locator("#kpi-green").inner_text().strip() == "1"
    assert page.locator("#kpi-offline").inner_text().strip() == "3"

    for name in (c_red_cap, c_null, c_num):
        row = page.locator(f"#queue .q-row[data-cam='{name}']")
        assert row.count() == 1
        assert "a-offline" in (row.get_attribute("class") or "")
        assert "狀態不明" in row.inner_text()
        assert row.locator(".badge.green").count() == 0

    page.locator(f"#queue .q-row[data-cam='{c_red_cap}']").click()
    assert "狀態不明" in page.locator("#d-status").inner_text()
    assert "a-offline" in (page.locator("#d-status").get_attribute("class") or "")


def test_javascript_urls_blocked_and_station_name_escaped(console_page):
    page = console_page
    xss_name = '測試溪<img src=x onerror="window.__xss=1">站'
    cam = make_camera(xss_name, lon=120.95, lat=23.72)
    cam["影像連結網址"] = "javascript:window.__xss=2"
    st = make_status("red", red_since_offset=-30, red_hold_offset=86370, red_reason="debris_flow")
    st["imageUrl"] = "javascript:window.__xss=3"
    st["rawUrl"] = "javascript:window.__xss=4"
    st["history"] = ["javascript:window.__xss=5"]
    st["historyRaw"] = ["vbscript:window.__xss=6"]

    mock = LiveMock([cam], {xss_name: st})
    _open_live(page, mock)

    # No injected <img> inside station name or any javascript:/vbscript: href/src
    bad = page.evaluate(
        """() => {
            const badLinks = [...document.querySelectorAll('a[href], img[src]')]
                .map(el => el.getAttribute('href') || el.getAttribute('src') || '')
                .filter(u => /^\\s*(javascript|vbscript|data:text\\/html)/i.test(u));
            const injectedImgs = [...document.querySelectorAll('#queue .q-name img, #detail .d-name img, #feed-body img')].length;
            return { xss: window.__xss || 0, badLinks, injectedImgs };
        }"""
    )
    assert bad["xss"] == 0, bad
    assert bad["badLinks"] == [], bad
    assert bad["injectedImgs"] == 0, bad

    row = page.locator("#queue .q-row").first
    assert "<img" in row.locator(".q-name").inner_text()
    row.click()
    assert "<img" in page.locator(".d-name").inner_text()
    assert page.locator(".d-name a").count() == 0


# ======================================================================
# 3. Polling timeout, backoff, offline freeze, degraded states
# ======================================================================
def test_status_null_triggers_offline_and_preserves_old_data(console_page):
    page = console_page
    cams = make_fictional_fleet()[:2]
    c1, c2 = (c["攝影機名稱"] for c in cams)
    mock = LiveMock(
        cams,
        {
            c1: make_status("red", ts_offset=-10, red_since_offset=-30, red_hold_offset=86370, red_reason="debris_flow"),
            c2: make_status("green", ts_offset=-10),
        },
    )
    _open_live(page, mock)
    assert page.locator("#conn").get_attribute("data-state") == "online"
    assert page.locator("#kpi-red").inner_text().strip() == "1"

    # Now status returns JSON null
    page.unroute("**/camera_status.json*")
    page.unroute("**/api/status*")
    page.route("**/camera_status.json*", lambda r: r.fulfill(status=200, content_type="application/json", body="null"))
    page.route("**/api/status*", lambda r: r.fulfill(status=200, content_type="application/json", body="null"))
    _tick_poll(page)

    assert page.locator("#conn").get_attribute("data-state") == "offline"
    assert "連線中斷" in page.locator("#conn-txt").inner_text()
    strip = page.locator("#state-strip")
    assert strip.is_visible()
    assert strip.get_attribute("role") == "alert"
    assert "連不上監測伺服器" in strip.inner_text()
    assert "畫面停在" in strip.inner_text()
    # Old data preserved
    assert page.locator("#kpi-red").inner_text().strip() == "1"
    assert page.locator(f"#queue .q-row[data-cam='{c1}']").count() == 1


def test_hung_request_times_out_at_8s_without_stacking(console_page):
    page = console_page
    cams = make_fictional_fleet()[:2]
    mock = LiveMock(cams, {c["攝影機名稱"]: make_status("green") for c in cams})
    _open_live(page, mock)

    # Track in-flight status requests in page
    page.evaluate(
        """() => {
            window.__hang = true;
            window.__inFlight = 0;
            window.__maxInFlight = 0;
            const orig = window.fetch;
            window.fetch = (url, opts) => {
                if (window.__hang && (String(url).includes('camera_status.json') || String(url).includes('/api/status'))) {
                    window.__inFlight++;
                    window.__maxInFlight = Math.max(window.__maxInFlight, window.__inFlight);
                    return new Promise((_, reject) => {
                        const sig = opts && opts.signal;
                        if (sig) {
                            sig.addEventListener('abort', () => {
                                window.__inFlight--;
                                reject(new DOMException('Aborted', 'AbortError'));
                            }, { once: true });
                        }
                    });
                }
                return orig(url, opts);
            };
        }"""
    )

    # Advance past poll interval (5s) + 7s (still within 8s timeout) -> only 1 in-flight
    page.clock.run_for(5500 + 6500)
    page.wait_for_timeout(50)
    stats_mid = page.evaluate("() => ({ cur: window.__inFlight, max: window.__maxInFlight })")
    assert stats_mid["max"] == 1, stats_mid
    assert stats_mid["cur"] == 1, stats_mid

    # Advance past 8s timeout -> aborted -> offline, no piling up
    page.clock.run_for(2500)
    page.wait_for_timeout(120)
    assert page.locator("#conn").get_attribute("data-state") == "offline"
    assert page.evaluate("() => window.__inFlight") == 0
    assert page.evaluate("() => window.__maxInFlight") == 1


def test_offline_15min_keeps_stations_from_turning_nodata(console_page):
    page = console_page
    cams = make_fictional_fleet()[:2]
    c1, c2 = (c["攝影機名稱"] for c in cams)
    mock = LiveMock(
        cams,
        {
            c1: make_status("green", ts_offset=-5, beat=10),
            c2: make_status("yellow", ts_offset=-5, beat=10, yellow_reason="muddy_dominant"),
        },
    )
    _open_live(page, mock)
    assert page.locator("#kpi-green").inner_text().strip() == "1"
    assert page.locator("#kpi-yellow").inner_text().strip() == "1"
    assert page.locator("#kpi-offline").inner_text().strip() == "0"

    # Server goes offline
    page.unroute("**/camera_status.json*")
    page.unroute("**/api/status*")
    page.route("**/camera_status.json*", lambda r: r.abort())
    page.route("**/api/status*", lambda r: r.abort())

    # Trigger offline and advance 15 minutes
    page.clock.run_for(5500)
    page.wait_for_timeout(80)
    assert page.locator("#conn").get_attribute("data-state") == "offline"

    for _ in range(15):
        page.clock.run_for(60_000)
    page.wait_for_timeout(80)

    # Stations must NOT be marked 無回報
    assert page.locator("#kpi-offline").inner_text().strip() == "0"
    assert page.locator("#kpi-green").inner_text().strip() == "1"
    assert page.locator("#kpi-yellow").inner_text().strip() == "1"


def test_countdown_retry_now_and_recovery(console_page):
    page = console_page
    cams = make_fictional_fleet()[:1]
    mock = LiveMock(cams, {cams[0]["攝影機名稱"]: make_status("green")})
    _open_live(page, mock)

    # Fail status requests
    page.unroute("**/camera_status.json*")
    page.unroute("**/api/status*")
    fail_mode = {"on": True}

    def _status(route):
        if fail_mode["on"]:
            route.abort()
        else:
            route.fulfill(status=200, content_type="application/json", body=json.dumps(mock.status, ensure_ascii=False))

    page.route("**/camera_status.json*", _status)
    page.route("**/api/status*", _status)

    _tick_poll(page)
    strip = page.locator("#state-strip")
    assert strip.is_visible()
    cd1 = page.locator("#state-strip-countdown").inner_text()
    assert "秒後重試" in cd1
    assert page.locator("#state-strip-countdown").get_attribute("aria-hidden") == "true"

    page.clock.run_for(2000)
    page.wait_for_timeout(60)
    cd2 = page.locator("#state-strip-countdown").inner_text()
    assert cd2 != cd1, f"expected countdown to decrement: {cd1} vs {cd2}"

    # Recover and click 立即重試
    fail_mode["on"] = False
    page.locator("#btn-retry-now").click()
    page.wait_for_function("() => document.querySelector('#conn').getAttribute('data-state') === 'online'")
    assert not strip.is_visible()
    assert "連線正常" in page.locator("#conn-txt").inner_text()


def test_degraded_distinct_copy_for_acks_and_events_failure(console_page):
    page = console_page
    cams = make_fictional_fleet()[:2]
    mock = LiveMock(cams, {c["攝影機名稱"]: make_status("green") for c in cams})
    _open_live(page, mock)

    # 1) acks fails, events ok
    page.unroute("**/api/acks*")
    page.route("**/api/acks*", lambda r: r.fulfill(status=500, content_type="application/json", body="{}"))
    _tick_poll(page)
    assert page.locator("#conn").get_attribute("data-state") == "degraded"
    assert "部分異常" in page.locator("#conn-txt").inner_text()
    strip = page.locator("#state-strip")
    assert strip.is_visible()
    assert strip.get_attribute("role") == "status"
    acks_msg = strip.inner_text()
    assert "處置紀錄讀不到" in acks_msg

    # 2) acks recovers, events fails
    page.unroute("**/api/acks*")
    page.route("**/api/acks*", lambda r: r.fulfill(status=200, content_type="application/json", body='{"acks":{}}'))
    page.unroute("**/api/events*")
    page.route("**/api/events*", lambda r: r.fulfill(status=500, content_type="application/json", body="{}"))
    _tick_poll(page)
    assert page.locator("#conn").get_attribute("data-state") == "degraded"
    events_msg = strip.inner_text()
    assert "事件紀錄讀不到" in events_msg
    assert events_msg != acks_msg


# ======================================================================
# 4. Red -> unknown, yellow storm, yellow mute, debounce, event cap
# ======================================================================
def test_red_to_unknown_keeps_toast_and_prev_alert(console_page):
    page = console_page
    cams = make_fictional_fleet()[:2]
    c1 = cams[0]["攝影機名稱"]
    mock = LiveMock(cams, {c["攝影機名稱"]: make_status("green") for c in cams})
    _open_live(page, mock)

    # Escalate c1 -> red
    mock.status[c1] = make_status("red", ts_offset=5, red_since_offset=5, red_hold_offset=86405, red_reason="debris_flow")
    _tick_poll(page)
    assert page.locator("#toasts .toast.lv-red").count() == 1
    ev_before = page.evaluate("() => S.events.length")

    # c1 turns unknown (corrupt alert string)
    mock.status[c1] = make_status("green", ts_offset=10)
    mock.status[c1]["alert"] = "CORRUPT"
    _tick_poll(page)

    assert page.locator("#toasts .toast.lv-red").count() == 1
    assert page.evaluate("c => S.prevAlert.get(c)", c1) == "red"
    assert page.evaluate("() => S.events.length") == ev_before


def test_six_yellows_merge_storm_while_red_stays_individual(console_page):
    page = console_page
    cams = make_fictional_fleet()  # 8 stations
    mock = LiveMock(cams, {c["攝影機名稱"]: make_status("green") for c in cams})
    _open_live(page, mock)

    # 6 stations turn yellow + 1 turns red simultaneously
    for i in range(6):
        name = cams[i]["攝影機名稱"]
        mock.status[name] = make_status("yellow", ts_offset=5, yellow_reason="muddy_dominant")
    red_cam = cams[6]["攝影機名稱"]
    mock.status[red_cam] = make_status("red", ts_offset=5, red_since_offset=5, red_hold_offset=86405, red_reason="debris_flow")
    _tick_poll(page)

    strip = page.locator("#storm-strip")
    assert strip.is_visible()
    assert "6 站在 1 分鐘內轉為黃燈" in strip.inner_text()
    assert page.locator("#toasts .toast.lv-yellow").count() == 0
    assert page.locator("#toasts .toast.lv-red").count() == 1
    assert page.locator("#live-yellow > *").count() == 1

    # 1 more station turns yellow -> updates count, does NOT re-announce
    mock.status[cams[7]["攝影機名稱"]] = make_status("yellow", ts_offset=10, yellow_reason="muddy_dominant")
    _tick_poll(page)
    assert "7 站在 1 分鐘內轉為黃燈" in strip.inner_text()
    assert page.locator("#live-yellow > *").count() == 1

    # Click 查看黃燈 filter
    page.locator("#storm-filter-btn").click()
    assert page.locator(".kpi.yellow").get_attribute("aria-pressed") == "true"

    # After 60s with no new yellow escalations -> storm strip hides
    page.clock.run_for(61_000)
    assert not strip.is_visible()


def test_yellow_mute_does_not_silence_red_alarm(console_page):
    page = console_page
    cams = make_fictional_fleet()[:3]
    c_y, c_r = cams[0]["攝影機名稱"], cams[1]["攝影機名稱"]
    mock = LiveMock(cams, {c["攝影機名稱"]: make_status("green") for c in cams})
    init_js = """
    window.__beeps = [];
    window.AudioContext = class MockAC {
        constructor() { this.state = 'running'; this.currentTime = 0; this.destination = {}; }
        resume() { return Promise.resolve(); }
        createOscillator() {
            const osc = {
                type: 'sine',
                frequency: { value: 0 },
                connect() {},
                start() { window.__beeps.push(osc.frequency.value); },
                stop() {}
            };
            return osc;
        }
        createGain() {
            return {
                gain: { setValueAtTime() {}, linearRampToValueAtTime() {}, exponentialRampToValueAtTime() {} },
                connect() {}
            };
        }
    };
    window.webkitAudioContext = window.AudioContext;
    localStorage.setItem('dfm.console.v1', JSON.stringify({ sound: true, base: 'svg', abnormalOnly: true }));
    """
    _open_live(page, mock, init_script=init_js)

    # Enable yellow mute in memory
    page.evaluate("() => { audioUnlocked = true; muteYellow(10 * 60 * 1000); }")
    assert "黃燈" in page.locator("#sound-bar").inner_text()

    # Yellow escalation -> 0 beeps
    mock.status[c_y] = make_status("yellow", ts_offset=5, yellow_reason="muddy_dominant")
    _tick_poll(page)
    assert page.evaluate("() => window.__beeps.length") == 0

    # Red escalation -> 3 beeps!
    mock.status[c_r] = make_status("red", ts_offset=10, red_since_offset=10, red_hold_offset=86410, red_reason="debris_flow")
    _tick_poll(page)
    assert page.evaluate("() => window.__beeps.length") == 3


def test_yellow_third_bounce_debounced_and_merged(console_page):
    page = console_page
    cams = make_fictional_fleet()[:2]
    cam = cams[0]["攝影機名稱"]
    mock = LiveMock(cams, {c["攝影機名稱"]: make_status("green") for c in cams})
    _open_live(page, mock)

    for i in range(1, 4):
        mock.status[cam] = make_status("yellow", ts_offset=i * 20, yellow_reason="muddy_dominant")
        _tick_poll(page)
        if i <= 2:
            assert page.locator("#toasts .toast.lv-yellow").count() == 1
            assert page.locator("#live-yellow > *").count() == i
        else:
            assert page.locator("#toasts .toast.lv-yellow").count() == 0
            assert page.locator("#live-yellow > *").count() == 2
            assert "10 分鐘內第 3 次" in page.locator("#feed-body").inner_text()
        if i < 3:
            mock.status[cam] = make_status("green", ts_offset=i * 20 + 10)
            _tick_poll(page)


def test_event_cap_drops_non_red_first_preserving_red(console_page):
    page = console_page
    cams = make_fictional_fleet()[:2]
    mock = LiveMock(cams, {c["攝影機名稱"]: make_status("green") for c in cams})
    _open_live(page, mock)

    reds_left = page.evaluate(
        """() => {
            S.events = [];
            const t0 = Date.now() - 300000;
            addEvent({ ts: new Date(t0), cam: '測試紅站', level: 'red', msg: '紅燈警報', kind: 'alert' });
            for (let i = 1; i <= 250; i++) {
                addEvent({ ts: new Date(t0 + i * 1000), cam: '測試黃站' + i, level: 'yellow', msg: '黃燈', kind: 'alert' });
            }
            return {
                total: S.events.length,
                reds: S.events.filter(e => e.level === 'red').length,
                redCam: (S.events.find(e => e.level === 'red') || {}).cam || '',
            };
        }"""
    )
    assert reds_left["total"] == 200
    assert reds_left["reds"] == 1
    assert reds_left["redCam"] == "測試紅站"


# ======================================================================
# 5. Zero DOM mutation on unchanged poll (63 stations)
# ======================================================================
def test_zero_dom_mutations_on_unchanged_63_station_poll(console_page):
    page = console_page
    cams = [
        make_camera(f"測試站{i:02d}", lon=120.7 + (i % 9) * 0.05, lat=23.2 + (i // 9) * 0.12)
        for i in range(63)
    ]
    status = {
        c["攝影機名稱"]: (
            make_status("red", ts_offset=-5, red_since_offset=-30, red_hold_offset=86370, red_reason="debris_flow")
            if i == 0 else
            make_status("yellow", ts_offset=-5, yellow_reason="muddy_dominant")
            if i < 3 else
            make_status("green", ts_offset=-5)
        )
        for i, c in enumerate(cams)
    }
    mock = LiveMock(cams, status)
    page.clock.install(time=FIXED_BASE)
    page.clock.set_fixed_time(FIXED_BASE)
    mock.attach(page)
    page.set_viewport_size({"width": 1440, "height": 900})
    page.goto(f"{page._base_url}/web_gis/console.html?base=svg")
    page.wait_for_selector("#queue .q-row")
    # Select a station so #detail is populated
    page.locator("#queue .q-row").first.click()
    page.wait_for_selector("#d-status")
    page.wait_for_function("cam => S.seriesState.get(cam + '|24')?.state === 'ok'", arg=cams[0]["攝影機名稱"])

    # Run two unchanged polls under a MutationObserver (with fixed clock!)
    muts = page.evaluate(
        """async () => {
            const ids = ['#queue', '#map', '#map-svg', '#detail', '#wall', '#feed-body'];
            let count = 0;
            const obs = new MutationObserver(list => { count += list.length; });
            for (const sel of ids) {
                const el = document.querySelector(sel);
                if (el) obs.observe(el, { childList: true, subtree: true, attributes: true, characterData: true });
            }
            await poll();
            await poll();
            obs.disconnect();
            return count;
        }"""
    )
    assert muts == 0, f"Expected 0 DOM mutations on unchanged polls, got {muts}"


# ======================================================================
# 6. Trend chart: error/retry, late response guard, min/max downsample
# ======================================================================
def test_trend_chart_error_retry_late_response_and_downsample(console_page):
    page = console_page
    cams = make_fictional_fleet()[:2]
    c1, c2 = (c["攝影機名稱"] for c in cams)
    mock = LiveMock(cams, {c["攝影機名稱"]: make_status("green") for c in cams})
    _open_live(page, mock, use_clock=True)

    # Expand green section and select c1
    green_head = page.locator("#queue .sec-head.s-green")
    if green_head.get_attribute("aria-expanded") == "false":
        green_head.click()

    # 1) Metrics fail for c1 -> error overlay with 重試 button; clicking retries
    metrics_state = {"fail_c1": True, "calls_c1": 0}
    page.unroute("**/api/metrics/*")

    def _metrics(route):
        url = route.request.url
        if "hours=1.5" in url:
            pts = [
                {"t": fmt_ts(-3600 + i * 60), "alert": "green", "prop": {"clear_water": 0.2, "muddy_water": 0.1, "debris_flow": 0.0, "large_rock": 0.0}, "conf": {}}
                for i in range(60)
            ]
            route.fulfill(status=200, content_type="application/json", body=json.dumps({"points": pts}))
            return
        from urllib.parse import unquote
        if c2 in unquote(url):
            pts = [
                {"t": fmt_ts(-600 + i * 30), "alert": "yellow", "prop": {"clear_water": 0.1, "muddy_water": 0.5, "debris_flow": 0.0, "large_rock": 0.0}, "conf": {}}
                for i in range(20)
            ]
            route.fulfill(status=200, content_type="application/json", body=json.dumps({"points": pts}))
            return
        metrics_state["calls_c1"] += 1
        if metrics_state["fail_c1"]:
            route.fulfill(status=500, content_type="application/json", body="{}")
        else:
            pts = [
                {"t": fmt_ts(-1800 + i * 60), "alert": "green", "prop": {"clear_water": 0.3, "muddy_water": 0.05, "debris_flow": 0.0, "large_rock": 0.0}, "conf": {}}
                for i in range(30)
            ]
            route.fulfill(status=200, content_type="application/json", body=json.dumps({"points": pts}))

    page.route("**/api/metrics/*", _metrics)

    page.locator(f"#queue .q-row[data-cam='{c1}']").click()
    page.wait_for_selector("#d-chart-err:not(.hidden)")
    assert "讀取失敗" in page.locator("#d-chart-err").inner_text()

    metrics_state["fail_c1"] = False
    page.locator("#d-chart-retry").click()
    page.wait_for_selector("#d-chart-err.hidden", state="attached")
    assert metrics_state["calls_c1"] >= 2
    # The overlay hides as soon as the retry starts; let the reply land first.
    page.wait_for_function("cam => S.seriesState.get(cam + '|24')?.state === 'ok'", arg=c1)

    # 1b) Re-selecting a failed station retries automatically
    calls_before_reselect = metrics_state["calls_c1"]
    metrics_state["fail_c1"] = True
    page.evaluate("cam => { S.seriesState.set(cam + '|24', { state: 'error', points: [], error: 'err', seq: 0 }); }", c1)
    page.locator(f"#queue .q-row[data-cam='{c2}']").click()
    page.wait_for_timeout(50)
    page.locator(f"#queue .q-row[data-cam='{c1}']").click()
    page.wait_for_selector("#d-chart-err:not(.hidden)")
    assert metrics_state["calls_c1"] > calls_before_reselect

    # 2) Re-switching window: late 24h response must NOT overwrite 1.5h chart
    page.evaluate(
        """(cam) => {
            window.__resolveOld = null;
            const orig = window.fetch;
            window.__origFetch = orig;
            window.fetch = (url, opts) => {
                if (String(url).includes('/api/metrics/') && String(url).includes('hours=24')) {
                    return new Promise(res => {
                        window.__resolveOld = () => res(new Response(JSON.stringify({ points: [
                            { t: '2027-01-01 11:00:00', alert: 'red', prop: { debris_flow: 0.99 }, conf: {} },
                            { t: '2027-01-01 11:01:00', alert: 'red', prop: { debris_flow: 0.99 }, conf: {} }
                        ]}), { status: 200, headers: { 'Content-Type': 'application/json' } }));
                    });
                }
                return orig(url, opts);
            };
            // Start slow 24h fetch (force=true), then switch to 1.5h
            window.__pOld = loadSeries(cam, 24, true);
            document.querySelector('#chart-hours-seg button[data-hours="1.5"]').click();
        }""",
        c1,
    )
    page.wait_for_function(
        "cam => S.seriesState.get(cam + '|1.5')?.state === 'ok' && document.querySelector('#d-kv-samples')?.textContent === '60'",
        arg=c1,
    )
    late_res = page.evaluate(
        """async () => {
            const countBefore = document.querySelector('#d-kv-samples')?.textContent;
            window.__resolveOld();
            await window.__pOld;
            const countAfter = document.querySelector('#d-kv-samples')?.textContent;
            window.fetch = window.__origFetch;
            return { countBefore, countAfter, hours: S.chartHours };
        }"""
    )
    assert late_res["hours"] == 1.5
    assert late_res["countBefore"] == "60"
    assert late_res["countAfter"] == "60"

    # 3) Pure downsampleMinMax preserves spike inside flat bucket
    peak = page.evaluate(
        """() => {
            const pts = [];
            for (let i = 0; i < 1000; i++) {
                pts.push({ t: i * 1000, prop: { debris_flow: i === 333 ? 0.95 : 0.01 } });
            }
            const out = downsampleMinMax(pts, 'debris_flow', 50);
            return {
                len: out.length,
                maxV: Math.max(...out.map(p => p.v)),
                minV: Math.min(...out.map(p => p.v)),
                hasSpikeTs: out.some(p => p.t === 333000 && p.v === 0.95),
            };
        }"""
    )
    assert peak["len"] <= 100
    assert peak["maxV"] == 0.95
    assert peak["minV"] == 0.01
    assert peak["hasSpikeTs"] is True


# ======================================================================
# 7. Alerts and failures that must never be lost
# ======================================================================
_NOTIFY_STUB = """
window.__notes = [];
window.Notification = class { constructor(t, o) { window.__notes.push({ title: t, tag: o.tag }); } };
window.Notification.permission = 'granted';
localStorage.setItem('dfm.console.v1', JSON.stringify({ notify: true }));
"""


def test_first_ever_reading_being_red_still_alerts(console_page):
    page = console_page
    cams = make_fictional_fleet()[:2]
    c1, c2 = (c["攝影機名稱"] for c in cams)
    mock = LiveMock(cams, {c1: make_status("green")})
    _open_live(page, mock)
    assert page.locator("#toasts .toast").count() == 0
    mock.status[c2] = make_status("red", ts_offset=5, red_since_offset=4, red_reason="debris_flow")
    _tick_poll(page)
    assert page.locator("#toasts .toast.lv-red").count() == 1
    assert c2 in page.locator("#live-red").inner_text()


def test_red_and_yellow_notifications_do_not_replace_each_other(console_page):
    page = console_page
    cams = make_fictional_fleet()[:7]
    names = [c["攝影機名稱"] for c in cams]
    mock = LiveMock(cams, {n: make_status("green") for n in names})
    _open_live(page, mock, init_script=_NOTIFY_STUB)
    mock.status[names[0]] = make_status("red", ts_offset=5, red_since_offset=4, red_reason="debris_flow")
    for n in names[1:]:
        mock.status[n] = make_status("yellow", ts_offset=5, yellow_reason="muddy_dominant")
    _tick_poll(page)
    notes = page.evaluate("() => window.__notes")
    assert [n["title"] for n in notes] == ["土石流警報 1 站", "黃燈警示 6 站"]
    assert len({n["tag"] for n in notes}) == 2


def test_station_list_failure_is_visible_and_recovers(console_page):
    page = console_page
    cams = make_fictional_fleet()[:2]
    mock = LiveMock(cams, {c["攝影機名稱"]: make_status("green") for c in cams})
    state = {"ok": False}

    def _cams(route):
        if state["ok"]:
            route.fulfill(status=200, content_type="application/json", body=json.dumps(cams, ensure_ascii=False))
        else:
            route.fulfill(status=500, body="boom")

    page.clock.install(time=FIXED_BASE)
    mock.attach(page)
    page.route("**/cctv.json*", _cams)
    page.goto(f"{page._base_url}/web_gis/console.html?base=svg")
    page.wait_for_selector("#state-strip:not(.hidden)")
    assert page.locator("#conn").get_attribute("data-state") == "offline"
    assert "沒有監看任何測站" in page.locator("#state-strip").inner_text()
    state["ok"] = True
    page.locator("#btn-retry-now").click()
    page.wait_for_selector("#conn[data-state='online']")
    assert page.evaluate("() => S.view.length") == 2


def test_rejected_station_records_are_reported(console_page):
    page = console_page
    cams = make_fictional_fleet()[:2]
    mock = LiveMock([*cams, {"縣市": "測試縣"}], {c["攝影機名稱"]: make_status("green") for c in cams})
    _open_live(page, mock)
    page.wait_for_selector("#conn[data-state='degraded']")
    assert "1 筆格式不對" in page.locator("#state-strip").inner_text()


def test_flapping_station_keeps_one_feed_row_on_top(console_page):
    page = console_page
    cams = make_fictional_fleet()[:2]
    cam = cams[0]["攝影機名稱"]
    mock = LiveMock(cams, {c["攝影機名稱"]: make_status("green") for c in cams})
    _open_live(page, mock)
    for i in range(1, 7):
        mock.status[cam] = make_status("yellow", ts_offset=i * 12, yellow_reason="muddy_dominant")
        _tick_poll(page)
        mock.status[cam] = make_status("green", ts_offset=i * 12 + 6)
        _tick_poll(page)
    feed = page.evaluate("() => S.events.map(e => e.msg)")
    assert "第 6 次" in feed[0]
    assert len(feed) <= 5


def test_trend_refetches_after_cache_expires(console_page):
    page = console_page
    cams = make_fictional_fleet()[:1]
    name = cams[0]["攝影機名稱"]
    mock = LiveMock(cams, {name: make_status("green")})
    _open_live(page, mock)
    hits: list[str] = []
    page.on("request", lambda r: hits.append(r.url) if "/api/metrics/" in r.url else None)
    page.evaluate("n => select(n)", name)
    page.wait_for_function("n => S.seriesState.get(n + '|24')?.state === 'ok'", arg=name)
    _tick_poll(page, 20000)
    assert len(hits) == 1
    for _ in range(10):
        _tick_poll(page)
    assert len(hits) == 2
