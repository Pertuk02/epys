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
    from_addr: "m@x.it", date: base - i * 3600, snippet: "anteprima", unread: i < 3, has_att: i % 5 === 0, thread: "t", n: i === 0 ? 2 : 1,
    cat: i === 1 ? "richiesta" : i === 2 ? "newsletter" : "conversazione", cert: "probabile", rule: "Persona che conosci",
    color: "#e07a4a", account_address: "ale@gmail.com"}));
  window.__calls = [];
  window.__accounts = [{id: 1, kind: "gmail_imap", address: "ale@gmail.com", name: "Ale", color: "#e07a4a", state: "ok", detail: "", unread: 3,
    folders: [{id: "INBOX", name: "Inbox"}, {id: "SENT", name: "Sent"}]},
    {id: 2, kind: "imap", address: "uni@univpm.it", name: "Università", color: "#4a9be0", state: "reconnect", detail: "no", unread: 0, folders: []}];
  const api = {
    state: async () => ({ok: true, version: "0.1.0", settings: {lang: window.__lang || "it", theme: "dark", show_images: "never", initial_limit: 1000},
                         max: false, accounts: window.__accounts, google_client: false, pages: {home: "https://pertuk02.github.io/epys/", privacy: "https://pertuk02.github.io/epys/privacy.html", domain: "pertuk02.github.io"}}),
    accounts: async () => ({ok: true, accounts: window.__accounts}),
    messages: async (acc, folder, before, filter) => { __calls.push(["messages", before, filter]);
      const from = before ? all.findIndex(m => m.id === before[1]) + 1 : 0; return {ok: true, items: all.slice(from, from + 200)}; },
    search: async q => { __calls.push(["search", q]); return {ok: true, items: all.filter(m => m.subject.includes(q))}; },
    conversation: async (id) => { const m = all.find(x => x.id === id);
      const items = id === N ? [{...all[3], id: 9001, from_name: "Luca Rossi", from_addr: "luca@rossimecc.it", unread: false, date: m.date - 7200},
                               {...m, id}] : [m];
      return {ok: true, items, was_unread: m.unread ? [id] : []}; },
    avatars: async addrs => { __calls.push(["avatars", addrs]); const map = {};
      for (const a of addrs) map[a] = a === "luca@rossimecc.it" ? {u: "data:image/svg+xml;base64," + btoa('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><circle cx="5" cy="5" r="4" fill="#c00"/></svg>'), k: "logo"} : {u: "", k: ""};
      return {ok: true, map}; },
    message: async (id) => ({ok: true, message: {...(all.find(m => m.id === id) || {id, subject: "Oggetto 450", from_name: "Luca Rossi", from_addr: "luca@rossimecc.it", date: base - 7200, color: "#e07a4a", account_address: "ale@gmail.com"}), to: [["Ale", "ale@gmail.com"]], cc: [],
      text: "x", html_safe: "<p>Ciao</p>", images_blocked: true, attachments: [{id: 9, name: "WPS-114.pdf", size: 2048, cid: ""}]}}),
    today: async () => ({ok: true, reply: [{key: "reply:a:1", id: 450, subject: "Mi mandi la WPS-114?", who: "Marco Bianchi", addr: "marco@rossimecc.it", date: base - 86400, days: 1, n: 1}],
      wait: [{key: "wait:a:2", id: 449, subject: "Disegno telaio", who: "Luca Rossi", addr: "luca@rossimecc.it", date: base - 5 * 86400, days: 5, n: 1}],
      dates: [{key: "date:a:3:2099-01-15", id: 448, subject: "Riunione", who: "Marco", addr: "m@x.it", day: "2099-01-15", time: "10:00", kind: "evento", phrase: "riunione il 15/01 alle 10", late: false}],
      docs: [{key: "doc:a:4:WPS-114", id: 447, subject: "WPS aggiornata", who: "Luca", addr: "luca@rossimecc.it", date: base - 3600, code: "WPS-114", rev: "rev. B"}],
      progress: [300, 1000]}),
    todo: async (key, state, days) => { __calls.push(["todo", key, state, days]); return {ok: true}; },
    people: async q => ({ok: true, items: [{addr: "marco@rossimecc.it", name: "Marco Bianchi", company: "Rossimecc", received: 12, sent: 4, threads: 6, last: base, last_subject: "x"}]}),
    person: async addr => ({ok: true, person: {addr, name: "Marco Bianchi", company: "Rossimecc", received: 12, sent: 4, last: base, phones: ["071 2204567"],
      threads: [{id: 450, subject: "C-018 telaio", date: base}], docs: [{code: "WPS-114", rev: "rev. B", last: base, n: 2}], they_wait: [], you_wait: [], projects: [{id: 1, name: "Telaio Rossi"}]}}),
    projects: async () => ({ok: true, active: [{id: 1, kind: "code", key: "C-018", name: "Telaio Rossi", state: "active", n: 7, last: base}],
      proposals: [{kind: "code", key: "C-022", name: "C-022", threads: 3, n: 5, last: base}]}),
    project: async id => ({ok: true, project: {id, kind: "code", key: "C-018", name: "Telaio Rossi", n: 7, threads: [{id: 450, subject: "C-018 telaio", date: base, who: "Marco"}],
      people: [{addr: "marco@rossimecc.it", name: "Marco Bianchi"}], docs: [], dates: []}}),
    project_confirm: async (k, key, name) => { __calls.push(["confirm", k, key]); return {ok: true, id: 2}; },
    docs: async q => ({ok: true, items: [{code: "WPS-114", n: 2, last: base, revs: ["rev. A", "rev. B"]}]}),
    rules_list: async () => ({ok: true, rules: [{id: 1, field: "domain", value: "negozio.it", cat: "notifica"}]}),
    backup_info: async () => ({ok: true, folder: "", last: {}}),
    correct: async (id, cat, scope) => { __calls.push(["correct", id, cat, scope]); return {ok: true, changed: 4}; },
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
        pg.wait_for_selector(".orow")                       # si apre su «Oggi»
        pg.locator('[data-view="inbox"]').click()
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


def test_download_progress_in_sync_pill(page):
    page.evaluate("""() => {
      Epys.on('sync_state', {account: 1, state: 'syncing', detail: ''});
      Epys.on('sync_progress', {account: 1, done: 340, total: 1000});
    }""")
    page.wait_for_timeout(400)
    assert page.locator("#syncText").inner_text() == "Scarico 340 di 1000"
    assert page.locator("#syncBar").evaluate("b => b.style.width") == "34%"
    page.screenshot(path="/tmp/pill.png", clip={"x": page.viewport_size["width"] - 520, "y": 0, "width": 520, "height": 50})
    page.evaluate("() => Epys.on('sync_state', {account: 1, state: 'ok', detail: ''})")
    assert "Scarico" not in page.locator("#syncText").inner_text()


def test_conversation_count_strip_and_logo(page):
    first = page.locator(".row").first
    assert first.locator(".cnt").inner_text() == "2"
    first.click()
    page.wait_for_selector(".conv-row")
    assert page.locator(".conv-row").count() == 2 and page.locator(".conv-row.on .nm").inner_text() == "Marco 0"
    assert page.locator("#convHead").inner_text() == "Conversazione · 2 email"
    page.locator(".conv-row").first.click()
    page.wait_for_function("document.querySelector('#mFrom').textContent === 'Luca Rossi'")
    assert page.locator("#mAvatar .av.logo img").count() == 1          # logo arrivato e mostrato
    assert page.locator(".row").first.locator(".av").inner_text() == "M"   # iniziale per chi non ha logo
    page.screenshot(path="/tmp/conv.png")


def test_today_view_and_actions(page):
    page.locator('[data-org="today"]').click()
    page.wait_for_selector(".sec-h")
    heads = page.locator(".sec-h").all_inner_texts()
    assert [h.split("\n")[0] for h in heads] == ["DA RISPONDERE", "ASPETTO RISPOSTA", "SCADENZE ED EVENTI", "DOCUMENTI NUOVI"]
    assert "300 di 1000" in page.locator(".note-row").inner_text()
    assert page.locator('[data-org="today"] .n').inner_text() == "1"
    row = page.locator(".orow").first
    row.hover()
    row.locator("[data-done]").click()
    page.wait_for_function("__calls.some(c => c[0] === 'todo' && c[2] === 'done')")
    page.locator(".orow").nth(1).hover()
    page.locator(".orow").nth(1).locator("[data-snz]").click()
    page.locator('.opt[data-n="3"]').click()
    page.wait_for_function("__calls.some(c => c[0] === 'todo' && c[2] === 'snooze' && c[3] === 3)")
    page.screenshot(path="/tmp/today.png")


def test_people_projects_docs_cards(page):
    page.locator('[data-org="people"]').click()
    page.locator(".orow").first.click()
    page.wait_for_selector("#cardView h1")
    assert "Marco Bianchi" in page.locator("#cardView h1").inner_text() and "071 2204567" in page.locator("#cardView").inner_text()
    page.screenshot(path="/tmp/person.png")
    page.locator("#cardView [data-cid]").first.click()
    page.wait_for_selector("#backCard:not([hidden])")
    assert page.locator("#backCard").inner_text() == "← Marco Bianchi"
    page.locator("#backCard").click()
    page.wait_for_selector("#cardView:not([hidden])")
    page.locator('[data-org="projects"]').click()
    page.wait_for_selector("[data-ok]")
    page.locator("[data-ok]").click()
    page.wait_for_function("__calls.some(c => c[0] === 'confirm' && c[2] === 'C-022')")
    page.screenshot(path="/tmp/projects.png")
    page.locator('[data-org="docs"]').click()
    page.wait_for_selector(".orow[data-code]")
    assert "rev. A, rev. B" in page.locator(".orow[data-code]").inner_text()


def test_filters_tags_and_correction(page):
    assert page.locator(".chip").count() == 5
    page.locator('.chip[data-f="main"]').click()
    page.wait_for_function("__calls.some(c => c[0] === 'messages' && c[2] === 'main')")
    assert page.locator(".row .tag.c-richiesta").count() >= 1 and page.locator(".row .tag.c-newsletter").count() >= 1
    page.locator(".row").nth(1).click()
    page.wait_for_selector("#mCat")
    page.screenshot(path="/tmp/msgtags.png")
    page.locator("#mCat").click()
    page.screenshot(path="/tmp/correct.png")
    page.locator('.chip[data-c="notifica"]').click()
    page.locator('.opt[data-s="domain"]').click()
    page.locator("#crOk").click()
    page.wait_for_function("__calls.some(c => c[0] === 'correct' && c[2] === 'notifica' && c[3] === 'domain')")
    page.locator("#openSettings").click()
    page.wait_for_selector(".rule-row")
    assert "negozio.it" in page.locator(".rule-row").inner_text()
