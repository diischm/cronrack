"""Console: the one skin. Glass and Legacy are gone; light and dark are the only choice.

The rules it has to keep (project design rules, Dec 2026): no status dots, no glows, no pills
behind labels, no visible section titles on the overview, few colours, orange only for the
brand bars and the focus ring, status always in words. Plus everything the old skins already
promised: the unchanged CSP, no inline styles, theme-init first and not deferred, and JS
that never parses HTML strings.
"""

import re
from html.parser import HTMLParser
from pathlib import Path

import pytest
from django.conf import settings
from django.test import Client

from cronrack.middleware import CONTENT_SECURITY_POLICY

pytestmark = pytest.mark.django_db

SERVER = Path(settings.BASE_DIR)
TEMPLATES = SERVER / "templates"
STATIC = SERVER / "static" / "cronrack"
CSS = STATIC / "css"
JS = STATIC / "js"
SHEETS = ["tokens.css", "components.css", "pages.css"]

EXPECTED_CSP = (
    "default-src 'self'; "
    "img-src 'self' data:; "
    "style-src 'self'; "
    "script-src 'self'; "
    "manifest-src 'self'; "
    "worker-src 'self'; "
    "frame-ancestors 'none'; "
    "base-uri 'none'; "
    "form-action 'self'"
)


class HeadAssets(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tags: list[tuple[str, dict[str, str | None]]] = []

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "script" or (tag == "link" and values.get("rel") == "stylesheet"):
            self.tags.append((tag, values))


def assets(html: str):
    parser = HeadAssets()
    parser.feed(html)
    return parser.tags


def src(tag) -> str:
    return tag[1].get("src") or tag[1].get("href") or ""


def all_text(root: Path, pattern: str) -> dict[Path, str]:
    return {p: p.read_text(encoding="utf-8") for p in sorted(root.rglob(pattern))}


def strip_comments(css: str) -> str:
    return re.sub(r"/\*.*?\*/", "", css, flags=re.DOTALL)


# --- one skin ----------------------------------------------------------------------------------


def test_glass_and_legacy_files_are_gone():
    for name in ("css/glass.css", "js/glass.js", "js/host-preview.js"):
        assert not (STATIC / name).exists(), name


def test_no_skin_markers_left_anywhere():
    files = {**all_text(TEMPLATES, "*.html"), **all_text(JS, "*.js"), **all_text(CSS, "*.css")}
    for path, text in files.items():
        for marker in ("g-only", "legacy-only", "data-skin", "cronrack-skin-override"):
            assert marker not in text, f"{marker} in {path.name}"


@pytest.mark.parametrize("logged_in", [False, True])
def test_theme_init_first_then_the_three_sheets(client: Client, alice, logged_in):
    if logged_in:
        client.force_login(alice)
    tags = assets(client.get("/settings/" if logged_in else "/login/").content.decode())
    assert src(tags[0]).endswith("cronrack/js/theme-init.js")
    assert "defer" not in tags[0][1] and "async" not in tags[0][1]
    sheets = [src(t) for t in tags if t[0] == "link"]
    assert sheets[:3] == [f"/static/cronrack/css/{s}" for s in SHEETS]


def test_500_page_is_self_contained_and_console():
    tags = assets((TEMPLATES / "500.html").read_text(encoding="utf-8"))
    assert src(tags[0]) == "/static/cronrack/js/theme-init.js"
    assert "/static/cronrack/css/tokens.css" in [src(t) for t in tags]


def test_theme_init_reads_only_theme_and_motion():
    source = (JS / "theme-init.js").read_text(encoding="utf-8")
    assert '"cronrack-theme"' in source
    assert '"cronrack-reduce-motion"' in source
    for gone in ('"cronrack-skin"', '"cronrack-labels"', "data-labels", "data-entrance"):
        assert gone not in source, gone
    assert "prefers-color-scheme" in source  # System follows the device


def test_appearance_has_theme_and_motion_only(client: Client, alice):
    client.force_login(alice)
    html = client.get("/settings/appearance/").content.decode()
    for value in ("light", "dark", "system"):
        assert f'type="radio" name="theme" value="{value}"' in html
    assert 'name="skin"' not in html
    assert "pref-labels" not in html
    assert ">Reduce animations<" in html


# --- the design rules ----------------------------------------------------------------------------


def test_tokens_have_light_and_dark():
    tokens = (CSS / "tokens.css").read_text(encoding="utf-8")
    assert '[data-theme="dark"]' in tokens
    assert ':root, [data-theme="light"]' in tokens
    for name in ("--bg", "--panel", "--line", "--text", "--red", "--yellow", "--brand"):
        assert f"{name}:" in tokens, name


def test_no_big_radii_glows_or_neumorphic_shadows():
    for name in SHEETS:
        css = strip_comments((CSS / name).read_text(encoding="utf-8"))
        for value in re.findall(r"border-radius:\s*([^;}]+)", css):
            for part in value.split():
                if part.endswith("px"):
                    assert float(part[:-2]) <= 8, f"{name}: border-radius {value}"
        assert "text-shadow" not in css, name
        assert "glow" not in css.lower(), name
        assert "radial-gradient" not in css, name
        assert "linear-gradient(145deg" not in css, name  # the old raised-surface recipe


def test_orange_is_only_the_brand_and_the_focus_ring():
    for name in SHEETS[1:]:
        css = strip_comments((CSS / name).read_text(encoding="utf-8"))
        for match in re.finditer(r"([^{}]*)\{[^}]*var\(--brand\)", css):
            selector = match.group(1).strip()
            assert "brand" in selector, f"{name}: {selector}"


def test_no_status_dots_or_lamps_in_markup():
    for path, text in all_text(TEMPLATES, "*.html").items():
        assert 'class="lamp' not in text, path.name
        assert "components/lamp.html" not in text, path.name
    assert not (TEMPLATES / "components" / "lamp.html").exists()


def test_no_template_has_a_style_attribute_or_element():
    attr = re.compile(r"""\sstyle\s*=""", re.IGNORECASE)
    for path, text in all_text(TEMPLATES, "*.html").items():
        assert not attr.search(text), path.name
        assert "<style" not in text.lower(), path.name


def test_no_template_marks_data_safe():
    for path, text in all_text(TEMPLATES, "*.html").items():
        assert "|safe" not in text, path.name
        assert "mark_safe" not in text, path.name


@pytest.mark.parametrize("name", sorted(p.name for p in JS.glob("*.js")))
def test_js_never_parses_html(name):
    source = (JS / name).read_text(encoding="utf-8")
    for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write"):
        assert banned not in source, banned
    assert not re.search(r"\beval\(", source)
    assert 'setAttribute("style"' not in source
    assert "cssText" not in source


def test_csp_is_unchanged(client: Client, alice):
    assert CONTENT_SECURITY_POLICY == EXPECTED_CSP
    client.force_login(alice)
    for url in ("/", "/settings/", "/hosts/add/", "/activity/", "/network/", "/clusters/"):
        assert client.get(url)["Content-Security-Policy"] == EXPECTED_CSP, url


def test_tab_strip_has_no_vertical_overlap():
    # overflow-x: auto also makes overflow-y scroll, so a tab that sticks out 1px below the
    # strip gives it a vertical scrollbar.
    css = (STATIC / "css" / "components.css").read_text(encoding="utf-8")
    tab = css[css.index(".tab { ") : css.index(".tab:hover")]
    assert "margin-bottom" not in tab
