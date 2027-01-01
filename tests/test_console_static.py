"""Static guardrails for console.html, index.html, social metadata, and docs links."""
from __future__ import annotations

import ast
import re
import struct
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parent.parent
CONSOLE_HTML = ROOT / "web_gis" / "console.html"
INDEX_HTML = ROOT / "index.html"
PAGES_BASE = "https://maochen-yang.github.io/debris-flow-monitoring/"

# Covers SMP emoji blocks, Misc Symbols & Dingbats, Misc Technical playback
# icons, variation selectors, and ZWJ. Excludes plain typography like ©, →, ×.
EMOJI_RE = re.compile(
    "["
    "\U0001F000-\U0001FAFF"
    "\u231A-\u23FA"
    "\u25AA-\u25FE"
    "\u2600-\u27BF"
    "\u2B05-\u2B55"
    "\u200D"
    "\uFE0F"
    "]"
)


def _extract_reason_codes_from_py(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    codes: set[str] = set()
    reason_targets = {"red_reason", "yellow_reason"}

    def _collect_strings(node: ast.AST) -> None:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            val = node.value.strip()
            if val and re.fullmatch(r"[a-z0-9_]+", val):
                codes.add(val)
        elif isinstance(node, ast.IfExp):
            _collect_strings(node.body)
            _collect_strings(node.orelse)

    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for tgt in node.targets:
                if isinstance(tgt, ast.Name) and tgt.id in reason_targets:
                    _collect_strings(node.value)
        elif isinstance(node, ast.AnnAssign):
            if isinstance(node.target, ast.Name) and node.target.id in reason_targets and node.value:
                _collect_strings(node.value)
    return codes


def _extract_js_object_keys(html: str, const_name: str) -> set[str]:
    m = re.search(rf"\bconst\s+{re.escape(const_name)}\s*=\s*\{{(.*?)\}};", html, re.S)
    if not m:
        return set()
    body = m.group(1)
    return {a or b for a, b in re.findall(r"(?:['\"]([a-z0-9_]+)['\"]|\b([a-z0-9_]+))\s*:", body)}


def _parse_png_size(path: Path) -> tuple[int, int]:
    data = path.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n", f"{path} is not a valid PNG"
    chunk_type = data[12:16]
    assert chunk_type == b"IHDR", f"{path} missing IHDR chunk"
    width, height = struct.unpack(">II", data[16:24])
    return width, height


def test_no_emoji_in_html_pages() -> None:
    for path in (INDEX_HTML, CONSOLE_HTML):
        text = path.read_text(encoding="utf-8")
        hits = sorted(set(EMOJI_RE.findall(text)))
        assert not hits, f"{path.name} contains emoji/pictograph chars: {hits!r}"


def test_all_alert_reason_codes_have_zh_labels() -> None:
    py_codes = _extract_reason_codes_from_py(ROOT / "alert_logic.py") | _extract_reason_codes_from_py(
        ROOT / "yolo11m_seg_detectfromcctv_V3.PY"
    )
    assert py_codes, "expected to discover reason codes from alert_logic.py"

    html = CONSOLE_HTML.read_text(encoding="utf-8")
    mapped = _extract_js_object_keys(html, "ALERT_REASON_TW")
    assert mapped, "console.html missing ALERT_REASON_TW mapping"

    missing = sorted(py_codes - mapped)
    assert not missing, f"reason codes missing Chinese labels in ALERT_REASON_TW: {missing}"


def test_all_used_icons_have_symbol_definitions() -> None:
    html = CONSOLE_HTML.read_text(encoding="utf-8")
    symbols = set(re.findall(r'<symbol\s+id="i-([a-z0-9-]+)"', html))
    assert symbols, "console.html has no inline SVG <symbol id=\"i-...\"> sprite"

    used_use = set(re.findall(r'<use\s+href="#i-([a-z0-9-]+)"', html))
    used_fn = set(re.findall(r"\b(?:icon|iconEl)\(\s*['\"]([a-z0-9-]+)['\"]", html))
    used_map = set(re.findall(r"\bALERT_ICON_NAME\s*=\s*\{([^}]+)\}", html))
    map_names: set[str] = set()
    for block in used_map:
        map_names.update(re.findall(r":\s*['\"]([a-z0-9-]+)['\"]", block))

    used = used_use | used_fn | map_names
    assert used, "expected icon usages in console.html"
    missing = sorted(used - symbols)
    assert not missing, f"icons used without matching <symbol>: {missing}"


def test_favicon_and_og_metadata() -> None:
    required_og = [
        "og:title",
        "og:description",
        "og:type",
        "og:url",
        "og:image",
        "og:image:width",
        "og:image:height",
        "og:image:alt",
    ]
    og_image_urls: set[str] = set()

    for path in (INDEX_HTML, CONSOLE_HTML):
        html = path.read_text(encoding="utf-8")
        assert re.search(
            r'<link\s+[^>]*rel=["\']icon["\'][^>]*href=["\']data:image/svg\+xml', html, re.I
        ), f"{path.name} missing inline data URI SVG favicon"
        assert re.search(
            r'<meta\s+[^>]*name=["\']description["\'][^>]*content=["\'][^"\']+["\']', html, re.I
        ), f"{path.name} missing meta description"
        assert re.search(
            r'<meta\s+[^>]*name=["\']twitter:card["\'][^>]*content=["\']summary_large_image["\']',
            html,
            re.I,
        ), f"{path.name} missing twitter:card=summary_large_image"

        for prop in required_og:
            m = re.search(
                rf'<meta\s+[^>]*property=["\']{re.escape(prop)}["\'][^>]*content=["\']([^"\']+)["\']',
                html,
                re.I,
            )
            assert m, f"{path.name} missing {prop}"
            if prop == "og:image":
                og_image_urls.add(m.group(1))
            if prop == "og:url":
                assert m.group(1).startswith(PAGES_BASE), f"{path.name} og:url should start with {PAGES_BASE}"

    assert len(og_image_urls) == 1, f"expected consistent og:image across pages, got {og_image_urls}"
    img_url = next(iter(og_image_urls))
    assert img_url.startswith(PAGES_BASE), f"og:image must be absolute Pages URL under {PAGES_BASE}: {img_url}"
    rel = unquote(img_url[len(PAGES_BASE) :])
    img_path = ROOT / rel
    assert img_path.is_file(), f"og:image file does not exist: {img_path}"
    assert img_path.stat().st_size < 1_000_000, f"og:image exceeds 1 MB: {img_path.stat().st_size}"
    w, h = _parse_png_size(img_path)
    assert (w, h) == (1280, 640), f"og:image must be 1280x640, got {w}x{h}"


def test_markdown_relative_links_exist() -> None:
    md_files = [ROOT / "README.md"] + sorted((ROOT / "docs").glob("*.md"))
    link_re = re.compile(r"!?\[[^\]]*\]\(([^)]+)\)")
    broken: list[str] = []

    for md in md_files:
        text = md.read_text(encoding="utf-8")
        # Strip fenced code blocks before scanning links
        text = re.sub(r"```.*?```", "", text, flags=re.S)
        for target in link_re.findall(text):
            t = target.strip().split()[0]
            if not t or t.startswith(("#", "http://", "https://", "mailto:")):
                continue
            path_part = unquote(t.split("#", 1)[0])
            if not path_part:
                continue
            resolved = (md.parent / path_part).resolve()
            if not resolved.exists():
                broken.append(f"{md.relative_to(ROOT)} -> {t}")

    assert not broken, f"broken relative markdown links: {broken}"
