"""Browser tools against a local test site, in a headless Edge with a throwaway profile."""

from __future__ import annotations

import functools
import http.server
import threading

import pytest

from jarvis.tools import browser
from jarvis.tools.base import RiskTier, ToolError
from jarvis.tools.devices import check_url

INDEX = """<!doctype html><title>Test shop</title>
<h1>Test shop</h1><p>Welcome back.</p>
<a href="/second.html">Next page</a>
<form action="/second.html"><input type="search" name="q" aria-label="Search products"></form>
<label>Email <input id="email" value="me@example.com"></label>
<label>Secret word <input type="password" value="hunter2"></label>
<label>Card number <input autocomplete="cc-number"></label>
<select aria-label="Size"><option>Small</option><option>Medium</option></select>
<button onclick="document.title='ordered'">Place order</button>
<button onclick="document.title='saved'">Save draft</button>
"""
SECOND = "<!doctype html><title>Second</title><p>You made it.</p>"


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    root = tmp_path_factory.mktemp("site")
    (root / "index.html").write_text(INDEX, "utf-8")
    (root / "second.html").write_text(SECOND, "utf-8")
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(root))
    handler.log_message = lambda *a, **k: None
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


@pytest.fixture(scope="module")
def tools(tmp_path_factory):
    if not browser.available():
        pytest.skip("playwright not installed")
    session = browser.BrowserSession(profile=tmp_path_factory.mktemp("profile"), headless=True)
    try:
        session.call(lambda page: page.url)
    except ToolError as exc:
        pytest.skip(f"Edge not available: {exc}")
    yield {t.name: t for t in browser.build(session)}
    session.close()


@pytest.fixture
def home(tools, site):
    tools["browser_open"].run({"url": site + "/index.html"})
    return tools


def test_check_url_only_web_addresses():
    assert check_url("example.com") == "https://example.com"
    for bad in ("file:///C:/Windows/win.ini", "javascript:alert(1)", "edge://settings", "http://user:pw@host"):
        with pytest.raises(ToolError):
            check_url(bad)


def test_read_page_blanks_passwords(home):
    out = home["browser_read"].run({}).output
    assert "Test shop" in out and "Place order" in out and "me@example.com" in out
    assert "hunter2" not in out


def test_click_link_navigates_and_back(home):
    res = home["browser_click"].run({"target": "Next page"})
    assert "Second" in res.output
    assert "Test shop" in home["browser_back"].run({}).output


def test_vague_target_cannot_reach_a_final_button(home):
    with pytest.raises(ToolError, match="Place order"):
        home["browser_click"].run({"target": "Place"})


def test_named_final_button_needs_confirmation_and_then_clicks(home):
    click = home["browser_click"]
    assert click.risk_for({"target": "Place order"}) is RiskTier.DESTRUCTIVE
    assert click.risk_for({"target": "Save draft"}) is RiskTier.REVERSIBLE
    assert "ordered" in click.run({"target": "Place order"}).output


def test_never_types_secrets(home):
    typ = home["browser_type"]
    with pytest.raises(ToolError, match="never type passwords"):
        typ.run({"field": "Password", "text": "x"})
    with pytest.raises(ToolError, match="password or card"):
        typ.run({"field": "Secret word", "text": "x"})


def test_search_submit_is_reversible_other_submits_confirm(home):
    typ = home["browser_type"]
    assert typ.risk_for({"field": "Search products", "text": "x", "submit": True}) is RiskTier.REVERSIBLE
    assert typ.risk_for({"field": "Email", "text": "x", "submit": True}) is RiskTier.DESTRUCTIVE
    assert typ.risk_for({"field": "Email", "text": "x"}) is RiskTier.REVERSIBLE
    assert "Second" in typ.run({"field": "Search products", "text": "socks", "submit": True}).output


def test_type_and_select(home):
    home["browser_type"].run({"field": "Email", "text": "new@example.com"})
    home["browser_select"].run({"field": "Size", "option": "Medium"})
    out = home["browser_read"].run({}).output
    assert "new@example.com" in out and '"Medium" [selected]' in out


def test_allowed_url_restriction(home, site, monkeypatch):
    monkeypatch.setattr(browser, "ALLOWED_URL", lambda url: url.startswith(site))
    with pytest.raises(ToolError, match="outside the allowed"):
        home["browser_open"].run({"url": "https://example.com"})


def test_missing_element_is_reported(home):
    with pytest.raises(ToolError, match="browser_read"):
        home["browser_click"].run({"target": "No such thing"})


def test_browser_tools_travel_together_in_retrieval():
    from jarvis.memory.store import MemoryStore
    from jarvis.memory.tool_index import BROWSER, EXAMPLES, ToolSelector
    from jarvis.tools.registry import default_registry

    registry = default_registry()
    assert all(name in registry.names() and name in EXAMPLES for name in BROWSER)
    selector = ToolSelector(MemoryStore(), embedder=None, top_k=4)
    selector.index(registry.tools())
    chosen = selector.select("check the shop website for its opening hours")
    assert set(BROWSER) <= set(chosen)


@pytest.mark.parametrize(
    "request_text, web",
    [
        ("search google for weather in Chennai", True),
        ("read me the headlines on http://127.0.0.1:5000/news", True),
        ("find the price of socks on amazon.in", True),
        ("in the Jarvis Test Form, type Ada Lovelace in the name field", False),
        ("turn on dark mode in the test form, it's on the Advanced tab", False),
    ],
)
def test_web_and_desktop_requests_get_the_right_tools(request_text, web):
    from jarvis.memory.store import MemoryStore
    from jarvis.memory.tool_index import BROWSER, ToolSelector
    from jarvis.tools.registry import default_registry

    selector = ToolSelector(MemoryStore(), embedder=None, top_k=8)
    selector.index(default_registry().tools())
    chosen = set(selector.select(request_text))
    assert (set(BROWSER) <= chosen) if web else not (set(BROWSER) & chosen)


def test_sign_up_words_confirm_on_web_pages_only():
    from jarvis.tools import ui

    assert browser.is_final("Subscribe") and browser.is_final("Sign up free") and browser.is_final("Buy now")
    assert not browser.is_final("Next page")
    assert not ui.FINAL_WORDS.search("Subscribe to newsletter")  # ticking a desktop checkbox is harmless
