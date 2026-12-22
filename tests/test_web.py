"""La pagina con un'API finta (Playwright, Chromium). Saltato se Playwright non c'è."""
import json
import re
from pathlib import Path

import pytest

pw = pytest.importorskip("playwright.sync_api")
WEB = Path(__file__).resolve().parent.parent / "epys" / "web"

FAKE = """
(() => {
  const N = 450, base = Date.now() / 1000;
  const all = Array.from({length: N}, (_, i) => ({id: N - i, account: 1, subject: "Oggetto " + (N - i), from_name: "Marco " + i,
    from_addr: "m@x.it", date: base - i * 3600, snippet: "anteprima", unread: i < 3, has_att: i % 5 === 0, thread: "t",
    color: "#e07a4a", account_address: "ale@gmail.com"}));
  window.__calls = [];
  window.__accounts = [{id: 1, kind: "gmail_imap", address: "ale@gmail.com", name: "Ale", color: "#e07a4a", state: "ok", detail: "", unread: 3,
    folders: [{id: "INBOX", name: "Inbox"}, {id: "SENT", name: "Sent"}]},
    {id: 2, kind: "imap", address: "uni@univpm.it", name: "Università", color: "#4a9be0", state: "reconnect", detail: "no", unread: 0, folders: []}];
  const api = {
    state: async () => ({ok: true, version: "0.1.0", settings: {lang: window.__lang || "it", theme: "dark", show_images: "never", initial_limit: 1000},
                         max: false, accounts: window.__accounts, google_client: false, pages: {home: "https://pertuk02.github.io/epys/", privacy: "https://pertuk02.github.io/epys/privacy.html", domain: "pertuk02.github.io"}}),
    accounts: async () => ({ok: true, accounts: window.__accounts}),
    messages: async (acc, folder, before) => { __calls.push(["messages", before]);
      const from = before ? all.findIndex(m => m.id === before[1]) + 1 : 0; return {ok: true, items: all.slice(from, from + 200)}; },
    search: async q => { __calls.push(["search", q]); return {ok: true, items: all.filter(m => m.subject.includes(q))}; },
    message: async (id) => ({ok: true, message: {...all.find(m => m.id === id), to: [["Ale", "ale@gmail.com"]], cc: [],
      text: "x", html_safe: "<p>Ciao</p>", images_blocked: true, attachments: [{id: 9, name: "WPS-114.pdf", size: 2048, cid: ""}]}}),
    sync_now: async () => ({ok: true}), set: async () => ({ok: true, settings: {}}), js_log: async () => true,
    win_minimize: () => {}, win_toggle_max: async () => false, win_close: () => {}, begin_resize: async () => true,
  };
  window.pywebview = {api};
})();
"""


@pytest.fixture
def page():
    with pw.sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page(viewport={"width": 1366, "height": 800})
        errors = []
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.add_init_script(FAKE)
        pg.goto((WEB / "index.html").as_uri())
        pg.wait_for_selector(".row")
        yield pg
        assert errors == []
        b.close()


def test_list_renders_and_paginates(page):
    assert page.locator(".row").count() == 200
    page.locator("#rows").evaluate("el => el.scrollTop = el.scrollHeight")
    page.wait_for_function("document.querySelectorAll('.row').length === 400")
    assert page.locator(".row.unread").count() == 3


def test_reconnect_badge_visible(page):
    assert page.locator("#accs .badge").first.inner_text() == "Ricollega"
    assert "1" in page.locator("#syncText").inner_text()


def test_open_message_shows_blocked_images_and_attachment(page):
    page.locator(".row").first.click()
    page.wait_for_selector("#msg:not([hidden])")
    assert page.locator("#imgBar").is_visible() and "WPS-114.pdf" in page.locator("#atts").inner_text()
    assert page.locator("#body").get_attribute("sandbox") == "allow-popups allow-popups-to-escape-sandbox"


def test_search_shortcut_and_escape(page):
    page.keyboard.press("Control+K")
    page.keyboard.type("449")
    page.wait_for_function("document.querySelector('#listTitle').textContent.includes('449')")
    assert page.locator(".row").count() == 1
    page.keyboard.press("Escape")
    page.wait_for_function("document.querySelectorAll('.row').length === 200")


def test_all_keys_in_both_languages():
    src = (WEB / "i18n.js").read_text(encoding="utf-8")
    keys = lambda part: set(re.findall(r'(?:^\s+|",\s*)(\w+):\s*"', part, re.M))
    it, en = keys(src.split("en: {")[0].split("it: {")[1]), keys(src.split("en: {")[1])
    assert it - en == set() and en - it == set()
    used = set(re.findall(r"\bt\(\"(\w+)\"", (WEB / "app.js").read_text(encoding="utf-8")))
    used |= set(re.findall(r'data-i18n(?:-ph|-title)?="(\w+)"', (WEB / "index.html").read_text(encoding="utf-8")))
    assert {u for u in used if not u.endswith("_")} - en == set()
