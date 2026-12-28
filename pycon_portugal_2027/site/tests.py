import datetime as dt
import json
import re
from zoneinfo import ZoneInfo

import pytest
from django.conf import settings

from pycon_portugal_2027.site import context_processors
from pycon_portugal_2027.site import important_dates
from pycon_portugal_2027.site.context_processors import SITE_MENU
from pycon_portugal_2027.site.templatetags import markdown_extras
from pycon_portugal_2027.site.views import front_matter


def menu_urls():
    for entry in SITE_MENU.values():
        if isinstance(entry, dict):
            yield from entry.values()


def test_home(client):
    response = client.get("/")
    assert response.status_code == 200
    assert b"PyCon Portugal 2027" in response.content


@pytest.mark.parametrize("url", sorted(menu_urls()))
def test_menu_pages_render(client, url):
    assert client.get(url).status_code == 200


def test_missing_trailing_slash_redirects(client):
    assert client.get("/talks/cfp").status_code == 301


def test_unknown_page_is_404(client):
    assert client.get("/nope/").status_code == 404
    assert client.get("/talks/nope/").status_code == 404


def test_security_headers(client):
    response = client.get("/")
    assert response["X-Frame-Options"] == "DENY"
    assert response["X-Content-Type-Options"] == "nosniff"
    assert response["Referrer-Policy"] == "same-origin"
    assert response["Cross-Origin-Opener-Policy"] == "same-origin"
    assert "camera=()" in response["Permissions-Policy"]
    csp = response["Content-Security-Policy"]
    assert "frame-ancestors 'none'" in csp
    assert "object-src 'none'" in csp
    assert "font-src 'self';" in csp


def test_inline_scripts_carry_the_csp_nonce(client):
    response = client.get("/")
    nonce = re.search(r"'nonce-([^']+)'", response["Content-Security-Policy"]).group(1)
    html = response.content.decode()
    # Executable inline scripts (JSON-LD is data, not code, so CSP ignores it)
    scripts = re.findall(r"<script(?![^>]*\bsrc=)(?![^>]*application/ld\+json)([^>]*)>", html)
    assert scripts
    assert all(f'nonce="{nonce}"' in attrs for attrs in scripts)
    # Inline event handlers can't take a nonce, so the CSP would block them
    assert not re.search(r"<[^>]+\son[a-z]+=", html)


def test_favicon_redirects_to_logo(client):
    response = client.get("/favicon.ico")
    assert response.status_code == 301
    assert response["Location"].endswith("logo-pycon2027.png")


def sitemap_urls(client):
    sitemap = client.get("/sitemap.xml").content.decode()
    return [url.removeprefix("https://2027.pycon.pt") for url in re.findall(r"<loc>(.*?)</loc>", sitemap)]


def structured_data(response):
    script = re.search(r'<script type="application/ld\+json">(.*?)</script>', response.content.decode(), re.DOTALL)
    return {node["@type"]: node for node in json.loads(script.group(1))["@graph"]}


def test_sitemap_lists_every_content_page(client):
    urls = sitemap_urls(client)
    assert "/" in urls
    assert set(menu_urls()) <= set(urls)
    for url in urls:
        assert client.get(url).status_code == 200, url


def test_robots_points_to_sitemap(client):
    response = client.get("/robots.txt")
    assert response["Content-Type"].startswith("text/plain")
    assert b"Sitemap: https://2027.pycon.pt/sitemap.xml" in response.content


@pytest.mark.parametrize("url", ["/talks/cfp/", "/information/", "/sponsors/sponsorship/"])
def test_pages_have_their_own_description(client, url):
    home = client.get("/").content.decode()
    page = client.get(url).content.decode()
    description = re.search(r'<meta name="description" content="(.*?)">', page).group(1)
    assert description
    assert description not in home
    assert f'<meta property="og:description" content="{description}">' in page


def test_every_content_page_has_a_description():
    # the description is read from the first Markdown file of each page
    for directory in settings.CONTENT_DIR.glob("**/"):
        files = sorted(directory.glob("*.md"))
        if files:
            assert front_matter(files[0]).get("description"), files[0]


def test_home_structured_data_has_the_event(client):
    nodes = structured_data(client.get("/"))
    assert {"Organization", "WebSite", "Event"} <= set(nodes)
    assert nodes["Event"]["startDate"] == "2027-04-22"
    assert len(nodes["Event"]["offers"]) == 3


def test_markdown_static_urls_go_through_static(monkeypatch):
    def fake_static(path):
        if path == "images/missing.png":
            raise ValueError(path)
        return f"/static/{path.replace('.', '.abc123.')}"

    monkeypatch.setattr(markdown_extras, "static", fake_static)
    html = (
        '<img src="/static/images/a.webp" srcset="/static/images/a-800.webp 800w, /static/images/a.webp 1200w">'
        '<a href="https://example.com/static/x.png">x</a><img src="/static/images/missing.png">'
        "<p>Files live in /static/images/a.webp</p>"
    )
    assert markdown_extras._versioned_static_urls(html) == (  # noqa: SLF001
        '<img src="/static/images/a.abc123.webp"'
        ' srcset="/static/images/a-800.abc123.webp 800w, /static/images/a.abc123.webp 1200w">'
        '<a href="https://example.com/static/x.png">x</a><img src="/static/images/missing.png">'
        "<p>Files live in /static/images/a.webp</p>"
    )


def freeze(monkeypatch, when):
    """Make ``when`` (a datetime, or a date at noon in Lisbon) the current time of the site."""
    if not isinstance(when, dt.datetime):
        when = dt.datetime.combine(when, dt.time(12), tzinfo=ZoneInfo(settings.TIME_ZONE))
    # timezone.localdate() reads timezone.now() too
    monkeypatch.setattr(context_processors.timezone, "now", lambda: when)


@pytest.mark.parametrize(("today", "is_open"), [(dt.date(2026, 11, 15), False), (dt.date(2026, 11, 16), True)])
def test_ticket_links_wait_for_sales_to_open(client, monkeypatch, today, is_open):
    freeze(monkeypatch, today)
    html = client.get("/").content.decode()
    assert ('badge--title">Coming soon' in html) is not is_open
    assert ("Buy ticket" in html) is is_open
    # the intro button points at the ticket prices until the shop opens
    assert ('href="#tickets">Grab your ticket' in html) is not is_open
    # nothing links to the closed pretix shop; the nav item is shown but disabled
    assert (f'href="{context_processors.EVENT["tickets"]}"' in html) is is_open
    assert ("site-nav__link--disabled" in html) is not is_open


@pytest.mark.parametrize(
    ("now", "is_open", "is_closed"),
    [
        (dt.date(2026, 11, 19), False, False),
        (dt.date(2026, 11, 20), True, False),
        # the deadline is midnight on 31 December Anywhere on Earth, noon on 1 January in UTC
        (dt.datetime(2027, 1, 1, 11, 59, tzinfo=dt.UTC), True, False),
        (dt.datetime(2027, 1, 1, 12, tzinfo=dt.UTC), False, True),
    ],
)
def test_cfp_link_follows_the_cfp(client, monkeypatch, now, is_open, is_closed):
    freeze(monkeypatch, now)
    html = client.get("/").content.decode()
    assert (f'href="{context_processors.EVENT["cfp"]}"' in html) is is_open
    assert ("CFP closed" in html) is is_closed


@pytest.mark.parametrize(
    ("now", "button"),
    [
        (dt.date(2026, 11, 19), '<span class="btn btn--soon">Coming soon</span>'),
        (
            dt.date(2026, 11, 20),
            (
                f'<a class="btn btn--magenta" href="{context_processors.EVENT["cfp"]}" target="_blank" rel="noopener">'
                "Submit a proposal"
            ),
        ),
        (dt.datetime(2027, 1, 1, 12, tzinfo=dt.UTC), '<span class="btn btn--soon">Submissions closed</span>'),
    ],
)
def test_cfp_page_button_follows_the_cfp(client, monkeypatch, now, button):
    freeze(monkeypatch, now)
    html = client.get("/talks/cfp/").content.decode()
    assert button in html
    # the [[cfp_button]] placeholder is replaced, not shown
    assert "[[" not in html


@pytest.mark.parametrize(
    ("url", "form"),
    [("/", "volunteers"), ("/", "grants"), ("/about/contact/", "volunteers"), ("/information/grants/", "grants")],
)
def test_pages_link_to_the_application_forms(client, url, form):
    html = client.get(url).content.decode()
    assert f'href="{context_processors.EVENT[form]}" target="_blank" rel="noopener"' in html
    assert "[[" not in html


def test_sponsorship_page_links_to_the_brochure(client):
    html = client.get("/sponsors/sponsorship/").content.decode()
    brochure = re.search(r'href="(/static/files/[^"]+\.pdf)"', html).group(1)
    response = client.get(brochure)
    assert response.status_code == 200
    assert response["Content-Type"] == "application/pdf"


@pytest.mark.parametrize(
    ("today", "done"),
    [
        (dt.date(2026, 11, 15), 0),
        # ticket sales and the CFP are open
        (dt.date(2026, 11, 20), 2),
        # January's dates are only known by the month: they get a check once it ends
        (dt.date(2027, 1, 31), 4),
        (dt.date(2027, 2, 1), 6),
        # every important date
        (dt.date(2027, 4, 24), 10),
    ],
)
def test_important_dates_get_a_check_once_they_come(client, monkeypatch, today, done):
    freeze(monkeypatch, today)
    html = client.get("/").content.decode()
    assert html.count('class="dates__check"') == done


def test_important_dates_are_listed_by_month(client):
    html = client.get("/").content.decode()
    months = re.findall(r'<dt class="dates__month text-\w+">([^<]+)</dt>', html)
    assert months == ["November 2026", "December 2026", "January 2027", "February 2027", "April 2027"]
    assert "20th · Call for Participation opens" in html
    assert "22nd &amp; 23rd · Main conference" in html
    assert "Grant applications deadline <small>(date to be announced)</small>" in html


@pytest.mark.parametrize(
    ("n", "expected"), [(1, "1st"), (2, "2nd"), (3, "3rd"), (4, "4th"), (11, "11th"), (22, "22nd")]
)
def test_ordinal(n, expected):
    assert important_dates.ordinal(n) == expected


@pytest.mark.parametrize(
    ("today", "is_shown"),
    [
        (dt.date(2027, 4, 14), False),
        (dt.date(2027, 4, 15), True),
        (dt.date(2027, 4, 24), True),
        (dt.date(2027, 4, 25), False),
    ],
)
def test_banner_links_to_the_conference_info_around_the_conference(client, monkeypatch, today, is_shown):
    freeze(monkeypatch, today)
    html = client.get("/").content.decode()
    assert (f'href="{context_processors.CONFERENCE_INFO_URL}"' in html) is is_shown


def test_conference_info_page_renders(client):
    response = client.get(context_processors.CONFERENCE_INFO_URL)
    assert response.status_code == 200
    assert b"During the conference" in response.content


def test_page_structured_data_has_breadcrumbs(client):
    nodes = structured_data(client.get("/talks/cfp/"))
    items = nodes["BreadcrumbList"]["itemListElement"]
    assert [item["name"] for item in items] == ["Home", "Call for Participation"]
    assert items[-1]["item"] == "https://2027.pycon.pt/talks/cfp/"
