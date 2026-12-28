"""The fake COM objects, fixtures and helpers the draft tests share.

Every address, path and subject here is synthetic.
"""
from __future__ import annotations

import json
import sys
import types
from pathlib import Path

import pytest

from app.cli import email_batch as main_batch
from src.outlook import mapi, process
from src.outlook.client import OutlookClient
from src.outlook.drafts import (
    CreatedDraft,
    DraftUpdateError,
    ReplySourceError,
)
from src.outlook.mapi import mark_body_html

REPO_ROOT = Path(__file__).resolve().parents[2]
SELF = "me@example.invalid"


@pytest.fixture
def attachment(tmp_path) -> Path:
    path = tmp_path / "note.txt"
    path.write_text("synthetic attachment", encoding="utf-8")
    return path


def _spec(**overrides) -> dict:
    spec = {"to": ["someone@example.invalid"], "subject": "A subject", "body_text": "Hello"}
    spec.update(overrides)
    return spec


# --------------------------------------------------------------- fake COM ---

class _FakePropertyAccessor:
    def __init__(self, calls: list, refuse: bool) -> None:
        self._calls = calls
        self._refuse = refuse

    def SetProperty(self, name: str, value: str) -> None:  # noqa: N802 - COM's spelling
        if self._refuse:
            raise RuntimeError("the store refused the property")
        self._calls.append(("SetProperty", name, value))


class _FakeComAttachments:
    def __init__(self, calls: list) -> None:
        self._calls = calls
        self.paths: list[str] = []
        self.content_ids: dict[str, str] = {}  # path -> Content-ID, for inline images

    def Item(self, index: int) -> types.SimpleNamespace:  # noqa: N802 - COM's spelling
        path = self.paths[index - 1]

        def get_property(name: str) -> str:
            if name != mapi.DASL_ATTACH_CONTENT_ID or path not in self.content_ids:
                raise RuntimeError("the property is unknown or cannot be found")
            return self.content_ids[path]

        return types.SimpleNamespace(PropertyAccessor=types.SimpleNamespace(GetProperty=get_property))

    @property
    def Count(self) -> int:  # noqa: N802 - COM's spelling
        return len(self.paths)

    def Add(self, path: str) -> None:  # noqa: N802 - COM's spelling
        self._calls.append(("Attachments.Add", path))
        self.paths.append(path)

    def Remove(self, index: int) -> None:  # noqa: N802 - COM's spelling
        self._calls.append(("Attachments.Remove", index))
        del self.paths[index - 1]


class _FakeComMail:
    """A new MailItem that logs every call, in order, and every body write.

    ``Display`` puts a signature into ``HTMLBody``, the way Outlook does when it
    opens the compose window for an account with a default signature.
    """

    SIGNATURE_HTML = '<html><body lang=EN><div id="_MailAutoSig">-- sig</div></body></html>'

    def __init__(self, refuse_property: bool = False) -> None:
        self.calls: list = []
        self.To = self.CC = self.BCC = self.Subject = ""
        self._html = ""
        self.EntryID = "draft-entry-1"
        self.Attachments = _FakeComAttachments(self.calls)
        self.PropertyAccessor = _FakePropertyAccessor(self.calls, refuse_property)

    @property
    def HTMLBody(self) -> str:  # noqa: N802 - COM's spelling
        return self._html

    @HTMLBody.setter
    def HTMLBody(self, value: str) -> None:  # noqa: N802 - COM's spelling
        self.calls.append(("HTMLBody=",))
        self._html = value

    def Display(self, modal: bool) -> None:  # noqa: N802 - COM's spelling
        self.calls.append(("Display", modal))
        self._html = self.SIGNATURE_HTML

    def Save(self) -> None:  # noqa: N802 - COM's spelling
        self.calls.append(("Save",))

    def Send(self) -> None:  # noqa: N802 - COM's spelling
        self.calls.append(("Send",))


class _FakeApplication:
    def __init__(self, mail: _FakeComMail) -> None:
        self.mail = mail
        self.created: list[int] = []

    def CreateItem(self, kind: int) -> _FakeComMail:  # noqa: N802 - COM's spelling
        self.created.append(kind)
        return self.mail


class FakeDraftClient:
    """Stands in for OutlookClient's draft surface."""

    def __init__(self, account_smtp: str = SELF, ref_stamped: bool = True) -> None:
        self.account_smtp = account_smtp
        self.ref_stamped = ref_stamped
        self.account_lookups = 0
        self.drafts: list[dict] = []
        self.updates: list[dict] = []

    def ensure_running(self, timeout: float = 60.0) -> None:
        return None

    def store(self):
        # The real client resolves its mailbox's store; nothing to resolve here.
        return self

    def default_account_smtp(self) -> str:
        self.account_lookups += 1
        return self.account_smtp

    refuse_create: ReplySourceError | None = None

    def create_draft(self, **kwargs) -> CreatedDraft:
        if self.refuse_create is not None:
            raise self.refuse_create
        self.drafts.append(kwargs)
        return CreatedDraft(
            entry_id="draft-entry-1",
            ref_stamped=self.ref_stamped and bool(kwargs["ref"]),
            ref_reason="" if self.ref_stamped else "SetProperty refused: synthetic",
            displayed=kwargs["display"],
        )

    refuse_update: DraftUpdateError | None = None

    def update_draft(self, **kwargs) -> CreatedDraft:
        if self.refuse_update is not None:
            raise self.refuse_update
        self.updates.append(kwargs)
        return CreatedDraft(entry_id=kwargs["entry_id"], ref_stamped=bool(kwargs["ref"]),
                            displayed=kwargs["display"])


@pytest.fixture
def batch_process(tmp_path, monkeypatch, capsys):
    """``main_batch.main`` with a temp config, no log file, a stub pythoncom
    and an Outlook client that records whether it was ever constructed."""
    cfg = {"outlook": {}}
    monkeypatch.setattr(main_batch, "load_config", lambda: cfg)
    monkeypatch.setattr(main_batch, "setup_logging", lambda: None)
    monkeypatch.setitem(sys.modules, "pythoncom", types.SimpleNamespace(
        CoInitialize=lambda: None, CoUninitialize=lambda: None,
    ))
    clients: list[FakeDraftClient] = []

    def run(
        spec: dict, account_smtp: str = SELF, extra: tuple[str, ...] = (),
        refuse_update: DraftUpdateError | None = None,
        refuse_create: ReplySourceError | None = None,
    ) -> tuple[int, dict, list[FakeDraftClient]]:
        def _factory(mailbox=None) -> FakeDraftClient:
            fake = FakeDraftClient(account_smtp=account_smtp)
            fake.refuse_update = refuse_update
            fake.refuse_create = refuse_create
            clients.append(fake)
            return fake

        monkeypatch.setattr(main_batch, "OutlookClient", _factory)
        spec_path = tmp_path / "spec.json"
        spec_path.write_text(json.dumps(spec), encoding="utf-8")
        code = main_batch.main(["draft", "--spec", str(spec_path), *extra])
        return code, json.loads(capsys.readouterr().out), clients

    return run


# ------------------------------------------------------- an existing draft ---

SIG = '<div id="_MailAutoSig">-- sig</div>'


def _marked(body: str) -> str:
    return f"<html><body lang=EN>{mark_body_html(body)}{SIG}</body></html>"


QUOTE = '<div id="quote">On a day, they wrote:<blockquote>original text</blockquote></div>'


# What Outlook's editor stores for a reply drafted with the compose window open
# (issue #105, read back live): the opening div survives, unquoted, the closing
# comment does not, and each paragraph is padded with an empty <o:p>.
WORD_REPLY = (
    "<html><body lang=EN><div class=WordSection1>"
    "<div id=archive-draft-body><p>New<o:p></o:p></p></div>"
    '<p class=MsoNormal><o:p>&nbsp;</o:p></p><div id="_MailAutoSig">-- sig</div>'
    '<div id="quote">On a day, they wrote:<blockquote>original text</blockquote></div>'
    "</div></body></html>"
)


class _FakeFolder:
    def __init__(self, entry_id: str) -> None:
        self.EntryID = entry_id


class _FakeExistingMail(_FakeComMail):
    def __init__(self, html: str, sent: bool = False, parent: str = "drafts") -> None:
        super().__init__()
        self._html = html
        self.Sent = sent
        self.Parent = _FakeFolder(parent)
        self.Attachments.paths = ["C:/synthetic/old-1.pdf", "C:/synthetic/old-2.pdf"]
        self.To, self.Subject = "old@example.invalid", "Old subject"

    def Display(self, modal: bool) -> None:  # noqa: N802 - COM's spelling
        # Reopening a saved draft shows it as it is; the signature is inserted
        # only when a new item is first displayed.
        self.calls.append(("Display", modal))


class _FakeNamespace:
    def __init__(self, mail: _FakeExistingMail | None) -> None:
        self.mail = mail

    def GetItemFromID(self, entry_id: str):  # noqa: N802 - COM's spelling
        if self.mail is None or entry_id != self.mail.EntryID:
            raise RuntimeError("The operation failed. An object could not be found.")
        return self.mail

    @property
    def DefaultStore(self):  # noqa: N802 - COM's spelling
        # The default store's folders are this namespace's (issue #108).
        return self

    def GetDefaultFolder(self, kind: int) -> _FakeFolder:  # noqa: N802 - COM's spelling
        assert kind == mapi.OL_FOLDER_DRAFTS
        return _FakeFolder("drafts")


class _FakeInspector:
    def __init__(self, item, on_close=None) -> None:
        self.CurrentItem = item
        self.closed_with: list[int] = []
        self._on_close = on_close

    def Close(self, mode: int) -> None:  # noqa: N802 - COM's spelling
        self.closed_with.append(mode)
        if self._on_close:
            self._on_close()


class _FakeInspectors:
    def __init__(self, inspectors: list[_FakeInspector]) -> None:
        self._inspectors = inspectors

    @property
    def Count(self) -> int:  # noqa: N802 - COM's spelling
        return len(self._inspectors)

    def Item(self, i: int) -> _FakeInspector:  # noqa: N802 - COM's spelling
        return self._inspectors[i - 1]


def _update(
    monkeypatch, mail: _FakeExistingMail | None, inspectors: list[_FakeInspector] | None = None, **overrides,
) -> CreatedDraft:
    client = OutlookClient()
    monkeypatch.setattr(client, "_namespace", lambda: _FakeNamespace(mail))
    # Never the real Outlook: the only one on this machine is the user's own.
    app = types.SimpleNamespace(Inspectors=_FakeInspectors(inspectors or []))
    monkeypatch.setattr(process, "get_active_application", lambda: app)
    kwargs = dict(
        entry_id="draft-entry-1", to=["a@example.invalid"], cc=[], bcc=[SELF],
        subject="New subject", body_html="<p>New</p>", attachments=["C:/synthetic/new.pdf"],
        ref="tok", display=False,
    )
    kwargs.update(overrides)
    return client.update_draft(**kwargs)
