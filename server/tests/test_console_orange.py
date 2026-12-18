"""Console: the signature orange, and the promises that keep it from looking like a status.

Orange has exactly four jobs (DESIGN.md): the logo bars, the focus ring, the current nav item's
underline (--brand) and the primary key's fill (--primary). Status is red and yellow only, and is a
word, a thin edge, a meter bar or a chart mark, never the fill of a key. These tests read the real
token values from tokens.css, so a later change to a colour has to keep the numbers.
"""

import math
import re
from pathlib import Path

from django.conf import settings

CSS = Path(settings.BASE_DIR) / "static" / "cronrack" / "css"
# Every sheet but tokens.css, which defines the colours (checked on its own below).
SHEETS = sorted(p.name for p in CSS.glob("*.css") if p.name != "tokens.css")
NAV_CURRENT = '.bottom-nav .seg[aria-current="page"]'
ORANGE_VAR = re.compile(r"var\(\s*(--(?:brand|primary|on-primary))\b")
STATUS_VAR = re.compile(r"var\(\s*--(?:red|yellow|amber|status-|meter-|edge|n-red|n-yellow)")
# Selectors that draw a key (button-like control): no status colour may fill or edge them.
KEY_SELECTOR = re.compile(r"\.btn|button|key|\.seg\b|\.seg[-_:\[.]")


def strip_comments(css: str) -> str:
    return re.sub(r"/\*.*?\*/", "", css, flags=re.DOTALL)


def rules(css: str) -> list[tuple[str, str]]:
    """(selector, body) pairs of the innermost rules; @media wrappers are dropped."""
    found = []
    for match in re.finditer(r"([^{}]*)\{([^{}]*)\}", strip_comments(css)):
        selector = match.group(1).strip()
        found.append((selector.split("{")[-1].strip(), match.group(2)))
    return found


def theme_tokens() -> dict[str, dict[str, str]]:
    """Every theme's custom properties, var() references resolved, dark inheriting light."""
    tokens_css = strip_comments((CSS / "tokens.css").read_text(encoding="utf-8"))
    blocks = {
        "light": re.search(r':root, \[data-theme="light"\] \{([^}]*)\}', tokens_css).group(1),
        "dark": re.search(r'\[data-theme="dark"\] \{([^}]*)\}', tokens_css).group(1),
    }
    raw = {name: dict(re.findall(r"(--[\w-]+):\s*([^;]+);", body)) for name, body in blocks.items()}
    raw["dark"] = {**raw["light"], **raw["dark"]}

    def resolve(values: dict[str, str], name: str, depth: int = 0) -> str:
        value = values[name].strip()
        ref = re.fullmatch(r"var\((--[\w-]+)\)", value)
        if ref and depth < 10:
            return resolve(values, ref.group(1), depth + 1)
        return value

    return {theme: {k: resolve(v, k) for k in v} for theme, v in raw.items()}


def rgb(hex_colour: str) -> tuple[float, float, float]:
    value = hex_colour.lstrip("#")
    assert re.fullmatch(r"[0-9a-fA-F]{6}", value), hex_colour
    return tuple(int(value[i : i + 2], 16) / 255 for i in (0, 2, 4))


def linear(channel: float) -> float:
    return channel / 12.92 if channel <= 0.04045 else ((channel + 0.055) / 1.055) ** 2.4


def luminance(hex_colour: str) -> float:
    r, g, b = (linear(c) for c in rgb(hex_colour))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a: str, b: str) -> float:
    la, lb = sorted((luminance(a), luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def over(top: str, ground: str, alpha: float) -> str:
    mixed = (t * alpha + g * (1 - alpha) for t, g in zip(rgb(top), rgb(ground), strict=True))
    return "#" + "".join(f"{round(c * 255):02x}" for c in mixed)


def lab(hex_colour: str) -> tuple[float, float, float]:
    r, g, b = (linear(c) for c in rgb(hex_colour))
    x = (r * 0.4124 + g * 0.3576 + b * 0.1805) / 0.95047
    y = r * 0.2126 + g * 0.7152 + b * 0.0722
    z = (r * 0.0193 + g * 0.1192 + b * 0.9505) / 1.08883

    def f(t: float) -> float:
        return t ** (1 / 3) if t > 0.008856 else 7.787 * t + 16 / 116

    return 116 * f(y) - 16, 500 * (f(x) - f(y)), 200 * (f(y) - f(z))


def delta_e(a: str, b: str) -> float:
    return delta_e_lab(lab(a), lab(b))


def delta_e_lab(first: tuple[float, float, float], second: tuple[float, float, float]) -> float:
    """CIEDE2000 colour difference (Sharma, Wu and Dalal 2005)."""
    l1, a1, b1 = first
    l2, a2, b2 = second
    c_bar = (math.hypot(a1, b1) + math.hypot(a2, b2)) / 2
    g = 0.5 * (1 - math.sqrt(c_bar**7 / (c_bar**7 + 25**7)))
    a1p, a2p = (1 + g) * a1, (1 + g) * a2
    c1p, c2p = math.hypot(a1p, b1), math.hypot(a2p, b2)
    h1p = math.degrees(math.atan2(b1, a1p)) % 360
    h2p = math.degrees(math.atan2(b2, a2p)) % 360
    dh = h2p - h1p
    if dh > 180:
        dh -= 360
    elif dh < -180:
        dh += 360
    d_l, d_c = l2 - l1, c2p - c1p
    d_h = 2 * math.sqrt(c1p * c2p) * math.sin(math.radians(dh / 2))
    l_bar, cp_bar = (l1 + l2) / 2, (c1p + c2p) / 2
    h_bar = (h1p + h2p) / 2 if abs(h1p - h2p) <= 180 else (h1p + h2p + 360) / 2
    t = (
        1
        - 0.17 * math.cos(math.radians(h_bar - 30))
        + 0.24 * math.cos(math.radians(2 * h_bar))
        + 0.32 * math.cos(math.radians(3 * h_bar + 6))
        - 0.20 * math.cos(math.radians(4 * h_bar - 63))
    )
    d_theta = 30 * math.exp(-(((h_bar - 275) / 25) ** 2))
    r_c = 2 * math.sqrt(cp_bar**7 / (cp_bar**7 + 25**7))
    s_l = 1 + 0.015 * (l_bar - 50) ** 2 / math.sqrt(20 + (l_bar - 50) ** 2)
    s_c = 1 + 0.045 * cp_bar
    s_h = 1 + 0.015 * cp_bar * t
    r_t = -math.sin(math.radians(2 * d_theta)) * r_c
    return math.sqrt(
        (d_l / s_l) ** 2 + (d_c / s_c) ** 2 + (d_h / s_h) ** 2 + r_t * (d_c / s_c) * (d_h / s_h)
    )


# --- the helpers themselves ------------------------------------------------------------------


def test_contrast_and_delta_e_match_known_values():
    assert round(contrast("#000000", "#ffffff"), 2) == 21.0
    assert round(contrast("#767676", "#ffffff"), 2) == 4.54
    # Sharma, Wu and Dalal 2005, test data pairs 1, 7 and 17.
    assert round(delta_e_lab((50, 2.6772, -79.7751), (50, 0, -82.7485)), 4) == 2.0425
    assert round(delta_e_lab((50, 0, 0), (50, -1, 2)), 4) == 2.3669
    assert round(delta_e_lab((50, 2.5, 0), (73, 25, -18)), 4) == 27.1492
    assert delta_e("#336699", "#336699") == 0
    assert math.isclose(delta_e("#ff0000", "#00ff00"), delta_e("#00ff00", "#ff0000"))
    assert round(delta_e("#000000", "#ffffff"), 3) == 100


# --- where orange may appear -----------------------------------------------------------------


def parts(selector: str) -> list[str]:
    return [part.strip() for part in selector.split(",")]


def css(name: str) -> str:
    return (CSS / name).read_text(encoding="utf-8")


def test_orange_has_four_jobs_and_no_others():
    """--brand: the logo bars and the current nav underline. --primary / --on-primary: the
    primary key only. (The focus ring has its own token, --focus.)"""
    for name in SHEETS:
        for selector, body in rules(css(name)):
            used = set(ORANGE_VAR.findall(body))
            if "--brand" in used:
                for part in parts(selector):
                    assert ".brand" in part or part == NAV_CURRENT, f"{name}: {part}"
            if used & {"--primary", "--on-primary"}:
                for part in parts(selector):
                    assert ".btn--primary" in part, f"{name}: {part}"


def test_tokens_point_nothing_else_at_the_oranges():
    """In tokens.css only --primary, --on-primary, --brand and --focus hold the oranges; no alias
    (--accent, --key …) may refer to them, or every "on" state would turn orange."""
    tokens_css = strip_comments(css("tokens.css"))
    for name, value in re.findall(r"(--[\w-]+):\s*([^;]+);", tokens_css):
        assert not ORANGE_VAR.search(value), f"tokens.css: {name}: {value}"
        assert "--focus" not in value, f"tokens.css: {name}: {value}"
    for theme, tokens in theme_tokens().items():
        oranges = {
            tokens["--primary"].lower(),
            tokens["--brand"].lower(),
            tokens["--focus"].lower(),
        }
        allowed = {"--primary", "--brand", "--focus"}
        for name, value in tokens.items():
            if value.lower() in oranges:
                assert name in allowed, (theme, name, value)


def test_current_nav_item_is_underlined_in_brand_orange_and_bold():
    bodies = [body for selector, body in rules(css("pages.css")) if NAV_CURRENT in parts(selector)]
    joined = " ".join(bodies)
    assert "border-bottom-color: var(--brand)" in joined
    # Not colour alone: the current item is also the full text colour and bold.
    assert "color: var(--text)" in joined
    assert "font-weight: 600" in joined


def test_forced_colors_marks_only_the_current_nav_item():
    pages = strip_comments(css("pages.css"))
    block = re.search(r"@media[^{]*forced-colors: active[^{]*\{(.*?)\n\}", pages, re.DOTALL)
    assert block, "no forced-colors block in pages.css"
    assert ".bottom-nav .seg { border-bottom-color: Canvas; }" in block.group(1)
    assert f"{NAV_CURRENT} {{ border-bottom-color: Highlight; }}" in block.group(1)


def primary_rules() -> list[str]:
    return [body for selector, body in rules(css("components.css")) if ".btn--primary" in selector]


def test_every_primary_key_rule_uses_the_primary_tokens():
    bodies = primary_rules()
    assert len(bodies) >= 2  # rest, and hover / pressed
    for body in bodies:
        for prop, value in re.findall(r"(background[\w-]*|border[\w-]*color)\s*:\s*([^;]+)", body):
            assert value.strip() == "var(--primary)", (prop, value)
    assert any("color: var(--on-primary)" in body for body in bodies)


def test_switches_and_checkboxes_stay_ink():
    for name in SHEETS:
        for selector, body in rules(css(name)):
            if "checked" in selector:
                assert not ORANGE_VAR.search(body), f"{name}: {selector}"


# --- contrast (WCAG 2.1 AA) ------------------------------------------------------------------


def hover_opacity() -> float:
    values = [
        float(v) for body in primary_rules() for v in re.findall(r"opacity:\s*([\d.]+)", body)
    ]
    assert values, "the primary key's hover / pressed fade moved"
    return min(values)


def test_primary_key_text_contrast_both_themes():
    alpha = hover_opacity()
    for theme, tokens in theme_tokens().items():
        fill, text = tokens["--primary"], tokens["--on-primary"]
        assert contrast(fill, text) >= 4.5, theme
        # Hover and pressed fade the whole key over the panel it sits on.
        for ground in (tokens["--panel"], tokens["--bg"]):
            faded = contrast(over(fill, ground, alpha), over(text, ground, alpha))
            assert faded >= 4.5, (theme, ground)


def test_current_nav_underline_is_a_3_to_1_indicator_both_themes():
    for theme, tokens in theme_tokens().items():
        for ground in ("--panel", "--bg"):
            assert contrast(tokens["--brand"], tokens[ground]) >= 3, (theme, ground)


def test_focus_ring_is_visible_around_the_primary_key():
    for theme, tokens in theme_tokens().items():
        for ground in ("--panel", "--panel-2", "--bg"):
            assert contrast(tokens["--focus"], tokens[ground]) >= 3, (theme, ground)


# --- orange is never mistaken for a status ---------------------------------------------------


def test_primary_is_clearly_not_red_or_yellow_both_themes():
    """CIEDE2000 >= 15 between the key's orange and each status colour (the mocked #f26b2e was
    12.0 from dark red and read as a red action next to a 'Needs you' row)."""
    for theme, tokens in theme_tokens().items():
        for status in ("--red", "--yellow"):
            gap = delta_e(tokens["--primary"], tokens[status])
            assert gap >= 15, (theme, status, round(gap, 1))


def test_no_key_is_ever_filled_or_edged_with_a_status_colour():
    """Status is a word, a row edge, a meter bar or a chart mark, never a key's fill or border, so
    the orange primary key is the only coloured key on any page."""
    for name in SHEETS:
        for selector, body in rules(css(name)):
            if not any(KEY_SELECTOR.search(part) for part in parts(selector)):
                continue
            for prop, value in re.findall(r"(background[\w-]*|border[\w-]*)\s*:\s*([^;]+)", body):
                assert not STATUS_VAR.search(value), f"{name}: {selector} {prop}: {value}"
