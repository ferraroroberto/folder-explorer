"""Settings > Data structure, walked inside the Settings sheet test over the app's own route.

The viewer's behaviour is proven in project-scaffolding; this proves the app's
wiring: its databases, the sheet, the diagram and Copy Mermaid.
"""

from __future__ import annotations

from playwright.sync_api import Page, expect

from tests.e2e._surface import surface

# The clipboard API refuses, as on a page that is not a secure context, so the copy goes through a selected textarea.
# What was taken is recorded on the copy event: a textarea that could not take the selection records nothing.
_NO_CLIPBOARD_API = """() => {
  navigator.clipboard.writeText = () => Promise.reject(new Error('not a secure context'));
  document.addEventListener('copy', () => { window.__copied = document.activeElement.value || ''; });
}"""


def walk_data_structure(page: Page) -> None:
    group = page.locator("#dataStructure")
    rows = group.locator(".data-structure-row")
    expect(rows.locator(".settings-row-label")).to_have_text(["Scan history", "Scan index", "Email index", "Live mail index", "Usage log"])
    history, index, emails = rows.nth(0), rows.nth(1), rows.nth(2)
    expect(history.locator(".settings-row-value")).to_contain_text("tables")
    expect(index.locator(".settings-row-value")).to_contain_text("table")
    # The fixture searches another app's email index, so this app's own was never built.
    expect(emails.locator(".settings-row-value")).to_have_text("Unknown")
    group.scroll_into_view_if_needed()
    surface(page, "settings.data-structure")

    history.click()
    sheet = page.locator(".data-structure-sheet")
    expect(sheet).to_contain_text("saved_searches")
    page.evaluate(_NO_CLIPBOARD_API)
    sheet.locator(".schema-copy").click()
    expect(sheet.locator(".schema-status")).to_have_text("Mermaid copied")
    assert page.evaluate("() => window.__copied || ''").startswith("erDiagram")
    sheet.locator('[data-view="diagram"]').click()
    expect(sheet.locator('.schema-box[data-table="scans"]')).to_be_visible()
    surface(page, "settings.data-structure-sheet")
    sheet.locator(".schema-done").click()
    expect(sheet).to_be_hidden()

    emails.click()
    expect(sheet).to_contain_text("does not exist yet, or was moved")
    sheet.locator(".schema-close").click()
    expect(sheet).to_be_hidden()
