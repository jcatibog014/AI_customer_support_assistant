"""The Red pen clipboard look: every page wears it, dark mode matches itself, and the strict CSP holds."""
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from .conftest import text

ROOT = Path(__file__).parent.parent / "penpal"
CSS = (ROOT / "static" / "style.css").read_text(encoding="utf-8")


def luminance(hex_colour):
    rgb = [int(hex_colour[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def contrast(a, b):
    la, lb = sorted((luminance(a), luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def block(pattern):
    found = re.search(pattern, CSS, re.S).group(1)
    return dict(re.findall(r"(--[\w-]+):\s*(#[0-9a-fA-F]{6})\s*;", found))


LIGHT = block(r"\n:root \{(.*?)\n\}")
DARK = block(r":root\[data-theme=\"dark\"\] \{(.*?)\n\}")


def test_dark_mode_is_defined_twice_with_the_same_tokens():
    device = re.search(r"@media \(prefers-color-scheme: dark\) \{\s*:root:not\(\[data-theme=\"light\"\]\) \{(.*?)\n  \}", CSS, re.S).group(1)
    chosen = re.search(r":root\[data-theme=\"dark\"\] \{(.*?)\n\}", CSS, re.S).group(1)
    values = lambda part: sorted(" ".join(part.split()).split(";"))  # noqa: E731
    assert values(device) == values(chosen)
    assert set(LIGHT) == set(DARK)  # every colour has a dark version


@pytest.mark.parametrize("theme", [LIGHT, DARK], ids=["light", "dark"])
def test_text_is_easy_to_read(theme):
    """4.5:1 for text (WCAG AA): on the page, on cards, in the sidebar, on every note colour and on marked words."""
    for ink, paper in [("--ink", "--board"), ("--ink", "--surface"), ("--muted", "--surface"), ("--muted", "--board"),
                       ("--muted", "--surface-2"), ("--link", "--surface"), ("--link", "--board"), ("--on-accent", "--accent"),
                       ("--danger", "--surface"), ("--ok", "--ok-soft"), ("--warn", "--warn-soft"), ("--danger", "--danger-soft"),
                       ("--link", "--accent-soft"), ("--pen-ink", "--pen-soft"), ("--pen-ink", "--surface"), ("--on-ok", "--ok"),
                       ("--sidebar-ink", "--sidebar"), ("--sidebar-muted", "--sidebar"), ("--sidebar-ink", "--sidebar-hover"),
                       ("--ink", "--highlight")]:
        assert contrast(theme[ink], theme[paper]) >= 4.5, (ink, paper)


@pytest.mark.parametrize("theme", [LIGHT, DARK], ids=["light", "dark"])
def test_edges_can_be_seen(theme):
    """3:1 for the edges of text boxes, outlined buttons, red-pen citation tags, the clip and the focus ring."""
    for edge, paper in [("--control-border", "--surface"), ("--control-border", "--board"), ("--pen", "--surface"), ("--pen", "--pen-soft"),
                        ("--sidebar-edge", "--sidebar"), ("--sidebar-edge", "--sidebar-hover"), ("--card-rule", "--surface"), ("--focus", "--surface"), ("--focus", "--board")]:
        assert contrast(theme[edge], theme[paper]) >= 3, (edge, paper)


def test_the_login_shows_the_logo_name_and_the_demo(client):
    page = text(client.get("/login"))
    assert 'class="logo-mark"' in page and "Pen Pal" in page and "Replies written with a partner." in page
    assert "Explore the Demo" in page and "Ask an Admin for an invite link" in page


def test_signed_in_pages_have_the_menu_and_the_titled_head(agent):
    client, _ = agent
    page = text(client.get("/home"))
    assert 'class="sidebar"' in page and 'class="title-tab"' in page
    assert "A Customer Writes In" in page and "Pen Pal Drafts a Reply" in page and "You Check and Sign It" in page


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js isn't installed")
def test_the_scripts_have_no_syntax_errors():
    for script in (ROOT / "static").glob("*.js"):
        result = subprocess.run(["node", "--check", str(script)], capture_output=True, text=True)
        assert result.returncode == 0, f"{script.name}: {result.stderr}"


def test_no_inline_styles_or_scripts():
    for path in (ROOT / "templates").glob("*.html"):
        source = path.read_text(encoding="utf-8")
        assert 'style="' not in source, path.name
        assert not re.search(r"<script(?![^>]*\bsrc=)", source), path.name
    for script in (ROOT / "static").glob("*.js"):
        assert "style=" not in script.read_text(encoding="utf-8"), script.name  # the strict CSP blocks inline styles


def test_every_page_sends_the_strict_security_headers(client):
    response = client.get("/login")
    policy = response.headers["Content-Security-Policy"]
    assert "script-src 'self'" in policy and "style-src 'self'" in policy and "frame-ancestors 'none'" in policy
    assert response.headers["X-Content-Type-Options"] == "nosniff"


def test_the_fonts_are_on_this_site():
    for name in re.findall(r'url\("fonts/([\w.-]+)"\)', CSS):
        assert (ROOT / "static" / "fonts" / name).exists(), name


def test_the_logo_is_a_plain_square_svg():
    site = (ROOT / "static" / "icons" / "logo.svg").read_text(encoding="utf-8")
    assert site == (ROOT.parent / "docs" / "logo" / "pen-pal-logo.svg").read_text(encoding="utf-8")
    _, _, width, height = re.search(r'viewBox="([-\d. ]+)"', site).group(1).split()
    assert width == height  # browser tabs and phone icons are square
    assert "<title>Pen Pal</title>" in site and "<script" not in site and "<metadata" not in site
    assert "href=\"http" not in site  # nothing loaded from outside
