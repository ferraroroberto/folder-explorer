"""Every answer of the app, a refusal included, carries the framing, sniffing and referrer headers."""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.webapp.server import app

LOCAL = ("127.0.0.1", 50000)
ELSEWHERE = ("203.0.113.9", 50000)
EXPECTED = {
    "x-frame-options": "SAMEORIGIN",
    "content-security-policy": "frame-ancestors 'self'",
    "x-content-type-options": "nosniff",
    "referrer-policy": "same-origin",
}


def _carries_all(headers: dict[str, str]) -> bool:
    return all(headers.get(name) == value for name, value in EXPECTED.items())


def test_a_page_an_api_answer_and_a_refusal_carry_the_headers() -> None:
    with TestClient(app, client=LOCAL) as pc, TestClient(app, client=ELSEWHERE) as other:
        page = pc.get("/")
        api = pc.get("/api/version")
        signed_out = other.get("/api/searches")
        cross_site = pc.delete("/api/searches/987654", headers={"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "cors"})
    assert page.status_code == 200 and _carries_all(page.headers)
    assert api.status_code == 200 and _carries_all(api.headers)
    assert signed_out.status_code == 401 and _carries_all(signed_out.headers)
    assert cross_site.status_code == 403 and _carries_all(cross_site.headers)


def test_a_header_a_route_set_itself_is_kept() -> None:
    from fastapi import FastAPI
    from fastapi.responses import PlainTextResponse

    from app.webapp.security_headers import SecurityHeadersMiddleware

    mini = FastAPI()
    mini.add_middleware(SecurityHeadersMiddleware)

    @mini.get("/own")
    def own() -> PlainTextResponse:
        return PlainTextResponse("x", headers={"X-Content-Type-Options": "custom"})

    with TestClient(mini) as c:
        answer = c.get("/own")
    assert answer.headers.get_list("x-content-type-options") == ["custom"]
    assert answer.headers["x-frame-options"] == "SAMEORIGIN"
