"""Remote-control security contract: this app's redirect, replay and ticket behaviour.

The app's only outbound fetches (the Outlook bridge's hand-off to the running app and the install
probes' version check) go through ``src.safe_outbound.fetch``, so the redirect check drives that
helper with loopback allowed for the test's first hop. Contract: docs/ratchets/safety/security-ratchet.md
("Safe remote control"); the checks: fleet_ratchets.security_contract.
"""

from __future__ import annotations

from fleet_ratchets.security_contract import assert_redirect_to_metadata_refused

from src.safe_outbound import OutboundRefused, fetch


def test_a_redirect_to_the_metadata_address_is_refused() -> None:
    assert_redirect_to_metadata_refused(lambda url: fetch(url, allow_loopback=True), refused=OutboundRefused)


# security-contract-exempt: replay: the app serves no webhook route, so no signed delivery arrives to be replayed
# security-contract-exempt: ticket: the app opens no WebSocket and mints no ticket; every page-to-server call is plain HTTP behind the sign-in gate
