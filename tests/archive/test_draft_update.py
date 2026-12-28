"""``draft --update``: re-filling an unsent draft in place, and finding the marked
body region it replaces. The fake draft item is ``draft_support``'s.

Every address, path and subject here is synthetic.
"""
from __future__ import annotations

import types

import pytest

from app.cli import email_batch as main_batch
from src.email.batch import draft
from src.outlook import mapi
from src.outlook.drafts import (
    CreatedDraft,
    DraftUpdateError,
)
from src.outlook.mapi import (
    DASL_X_ARCHIVE_REF,
    mark_body_html,
    replace_marked_body_html,
)
from tests.archive.draft_support import (
    QUOTE,
    SELF,
    SIG,
    WORD_REPLY,
    FakeDraftClient,
    _FakeExistingMail,
    _FakeInspector,
    _marked,
    _spec,
    _update,
    batch_process,  # noqa: F401 - fixtures are used by name
)

# ------------------------------------------------------------ update (#80) ---

def test_the_marked_body_is_replaced_and_the_signature_kept():
    assert replace_marked_body_html(_marked("<p>old</p>"), "<p>new</p>") == _marked("<p>new</p>")


def test_a_body_with_its_own_nested_divs_is_replaced_whole():
    existing = _marked("<div><div>deep</div></div><p>tail of old</p>")

    assert replace_marked_body_html(existing, "<p>new</p>") == _marked("<p>new</p>")


def test_the_marker_is_found_after_outlook_requotes_it():
    existing = "<body><DIV ID=archive-draft-body><p>old</p></DIV>\n<!-- /archive-draft-body -->sig</body>"

    assert replace_marked_body_html(existing, "<p>new</p>") == f"<body>{mark_body_html('<p>new</p>')}sig</body>"


def test_a_region_whose_closing_comment_outlook_dropped_is_still_found():
    assert mapi.marked_body_region(WORD_REPLY) == "<p>New<o:p></o:p></p>"
    after = mapi.html_after_marked_region(WORD_REPLY)
    assert after is not None
    assert after.startswith('<p class=MsoNormal>') and "original text" in after and "archive-draft-body" not in after


def test_a_commentless_region_with_its_own_nested_divs_ends_at_its_own_div():
    existing = (
        "<body><div id=archive-draft-body><div><div>deep</div></div><p>tail</p></div>"
        f"{SIG}{QUOTE}</body>"
    )

    assert mapi.marked_body_region(existing) == "<div><div>deep</div></div><p>tail</p>"
    assert mapi.html_after_marked_region(existing) == f"{SIG}{QUOTE}</body>"


def test_the_body_of_a_commentless_reply_is_replaced_and_the_quote_kept():
    updated = replace_marked_body_html(WORD_REPLY, "<p>Newer</p>")

    assert updated is not None
    assert mapi.marked_body_region(updated) == "<p>Newer</p>"
    assert updated.endswith(WORD_REPLY[WORD_REPLY.index('<p class=MsoNormal>'):])
    assert updated.count("original text") == 1


def test_the_text_after_a_region_with_its_comment_is_the_same_text():
    existing = f"<body>{mark_body_html('<p>x</p>')}{SIG}{QUOTE}</body>"

    assert mapi.html_after_marked_region(existing) == f"{SIG}{QUOTE}</body>"
    assert mapi.html_after_marked_region("<body>no markers</body>") is None


@pytest.mark.parametrize("existing", [
    "", None, f"<html><body><p>no marker</p>{SIG}</body></html>",
    '<html><body><div id="archive-draft-body"><p>opened, never closed</p></body></html>',
])
def test_an_unmarked_body_has_no_replacement(existing):
    assert replace_marked_body_html(existing, "<p>new</p>") is None


def test_update_refills_the_same_item_keeps_the_signature_and_never_sends(monkeypatch):
    mail = _FakeExistingMail(_marked("<p>Old</p>"))

    updated = _update(monkeypatch, mail)

    assert (mail.To, mail.BCC, mail.Subject) == ("a@example.invalid", SELF, "New subject")
    assert mail.HTMLBody == _marked("<p>New</p>")
    assert mail.Attachments.paths == ["C:/synthetic/new.pdf"]
    assert mail.calls == [
        ("Attachments.Remove", 2), ("Attachments.Remove", 1),
        ("Attachments.Add", "C:/synthetic/new.pdf"),
        ("SetProperty", DASL_X_ARCHIVE_REF, "tok"),
        ("HTMLBody=",), ("Save",),
    ]
    assert ("Send",) not in mail.calls
    assert updated == CreatedDraft(entry_id="draft-entry-1", ref_stamped=True, displayed=False)


def test_update_keeps_the_inline_images_the_quote_and_signature_reference(monkeypatch):
    html = _marked('<img src="cid:body.png@synthetic">').replace("</body>", (
        '<img src="cid:Quoted.png@synthetic">'
        '<v:imagedata src="cid:sig%20logo.png@synthetic"/></body>'
    ))
    mail = _FakeExistingMail(html)
    inline = {
        "quoted.png": "quoted.png@SYNTHETIC",         # referenced after the region
        "sig.png": "<sig logo.png@synthetic>",        # bracketed id, encoded reference
        "body.png": "body.png@synthetic",             # referenced only by the replaced body
        "orphan.png": "orphan.png@synthetic",         # referenced by nothing
    }
    mail.Attachments.content_ids = inline
    mail.Attachments.paths += list(inline)

    _update(monkeypatch, mail)

    assert mail.Attachments.paths == ["quoted.png", "sig.png", "C:/synthetic/new.pdf"]


def test_an_updated_draft_can_be_shown_again(monkeypatch):
    mail = _FakeExistingMail(_marked("<p>Old</p>"))

    updated = _update(monkeypatch, mail, display=True)

    assert mail.calls[-2:] == [("Save",), ("Display", False)]
    assert mail.HTMLBody == _marked("<p>New</p>"), "Display after Save must not re-insert anything"
    assert updated.displayed is True


@pytest.mark.parametrize(("state", "entry_id", "code"), [
    ("missing", "draft-entry-1", "draft_not_found"),
    ("marked", "some-other-id", "draft_not_found"),
    ("sent", "draft-entry-1", "draft_not_editable"),
    ("inbox", "draft-entry-1", "draft_not_editable"),
    ("unmarked", "draft-entry-1", "draft_body_unmarked"),
])
def test_a_refused_update_names_why_and_leaves_the_item_untouched(monkeypatch, state, entry_id, code):
    mail = {
        "missing": None,
        "marked": _FakeExistingMail(_marked("<p>Old</p>")),
        "sent": _FakeExistingMail(_marked("<p>Old</p>"), sent=True),
        "inbox": _FakeExistingMail(_marked("<p>Old</p>"), parent="inbox"),
        "unmarked": _FakeExistingMail(f"<html><body><p>Old</p>{SIG}</body></html>"),
    }[state]
    before = None if mail is None else (mail.To, mail.Subject, mail.HTMLBody, list(mail.Attachments.paths))

    with pytest.raises(DraftUpdateError) as caught:
        _update(monkeypatch, mail, entry_id=entry_id)

    assert caught.value.code == code
    if mail is not None:
        assert mail.calls == []
        assert (mail.To, mail.Subject, mail.HTMLBody, list(mail.Attachments.paths)) == before


def test_the_update_document_says_it_updated():
    client = FakeDraftClient()
    spec = draft.parse_spec(_spec(ref="tok", bcc=["x@example.invalid"]))

    doc = draft.update(client, "draft-entry-1", spec, SELF)

    assert doc["verb"] == "draft" and doc["updated"] is True
    assert doc["entry_id"] == "draft-entry-1"
    assert doc["updated_at"] and "created_at" not in doc
    assert doc["bcc"] == ["x@example.invalid", SELF]
    assert client.drafts == [] and client.updates[0]["entry_id"] == "draft-entry-1"


def test_update_on_the_command_line_edits_rather_than_creates(batch_process):
    code, doc, clients = batch_process(_spec(ref="tok"), extra=("--update", " draft-entry-1 "))

    assert code == main_batch.EXIT_OK
    assert doc["updated"] is True
    assert clients[0].drafts == [] and clients[0].updates[0]["entry_id"] == "draft-entry-1"


def test_a_blank_update_id_is_bad_input_before_outlook(batch_process):
    code, doc, clients = batch_process(_spec(), extra=("--update", "  "))

    assert code == main_batch.EXIT_CANNOT_START
    assert doc["error"]["code"] == "bad_input"
    assert clients == []


def test_a_refused_update_exits_2_with_its_own_code(batch_process):
    refusal = DraftUpdateError("draft_body_unmarked", "no marked body region")

    code, doc, _ = batch_process(_spec(), extra=("--update", "draft-entry-1"), refuse_update=refusal)

    assert code == main_batch.EXIT_CANNOT_START
    assert doc["error"] == {"code": "draft_body_unmarked", "message": "no marked body region"}


def test_an_open_window_on_the_draft_is_saved_and_closed_before_the_update(monkeypatch):
    # The window's copy is saved first (here: the user typed a line), and the
    # update replaces the body of what it saved, not of the stale reference.
    mail = _FakeExistingMail(_marked("<p>Old</p>"))
    other = _FakeInspector(types.SimpleNamespace(EntryID="another-draft"))

    def _user_edit_saved() -> None:
        mail._html = _marked("<p>Old</p><p>typed by hand</p>")

    own = _FakeInspector(mail, on_close=_user_edit_saved)

    _update(monkeypatch, mail, inspectors=[other, own])

    assert own.closed_with == [mapi.OL_SAVE]
    assert other.closed_with == []
    assert mail.HTMLBody == _marked("<p>New</p>")


def test_an_unmarked_draft_is_refused_without_closing_its_open_window(monkeypatch):
    mail = _FakeExistingMail(f"<html><body><p>Old</p>{SIG}</body></html>")
    window = _FakeInspector(mail)

    with pytest.raises(DraftUpdateError, match="no marked body region"):
        _update(monkeypatch, mail, inspectors=[window])

    assert window.closed_with == []
