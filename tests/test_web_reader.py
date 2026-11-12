import json
from urllib.parse import urlsplit
from uuid import uuid4

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from server import web_reader as web, assistant_tools


def dns(monkeypatch, *addresses):
    monkeypatch.setattr(
        web.socket, "getaddrinfo", lambda *a, **kw: [(2, 1, 6, "", (ip, 443)) for ip in addresses]
    )


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "10.0.0.1",
        "192.168.1.1",
        "172.16.0.1",
        "169.254.169.254",
        "100.64.0.1",
        "::1",
        "fe80::1",
        "fc00::1",
        "fec0::1",
        "feff:ffff:ffff:ffff:ffff:ffff:ffff:ffff",
        "::ffff:127.0.0.1",
        "224.0.0.1",
        "64:ff9b::a00:1",
        "2002:a00:1::1",
    ],
)
def test_public_dns_rejects_private_mixed_and_transition_addresses(monkeypatch, address):
    dns(monkeypatch, "8.8.8.8", address)
    with pytest.raises(ValueError):
        web.public_address(urlsplit("https://example.test"))


@pytest.mark.parametrize(
    "url",
    [
        "http://example.test",
        "file:///etc/passwd",
        "https://user:password@example.test",
        "https://example.test:8443",
        "https://example.test/\r\nX:secret",
        "https://example.test:999999",
    ],
)
def test_unsafe_url_never_reaches_transport(monkeypatch, url):
    monkeypatch.setattr(web, "https_request", lambda *a, **k: pytest.fail("transport must not run"))
    with pytest.raises(HTTPException):
        web.read(url)


def test_redirects_revalidate_target_without_credentials_and_return_article(monkeypatch):
    calls = []

    def request(parsed, method, path, body, headers, **kw):
        calls.append((parsed.hostname, path))
        assert (
            method == "GET" and body is None and not {"Authorization", "Cookie", "Referer"} & headers.keys()
        )
        assert kw["resolve_address"] is web.public_address and kw["limit"] == web.MAX_BYTES
        kw["resolve_address"](parsed)
        if len(calls) == 1:
            return 302, {"location": "/article"}, b""
        return (
            200,
            {"content-type": "text/html; charset=utf-8"},
            b"<head><title>Title</title><script>secret</script></head><nav>Menu</nav><main><article><h1>Heading</h1><p>Verified article</p><table><tr><th>Product</th><th>Layer</th></tr><tr><td>Example</td><td>4</td></tr></table></article></main><footer>noise</footer>",
        )

    dns(monkeypatch, "8.8.8.8")
    monkeypatch.setattr(web, "https_request", request)
    result = web.read("https://example.test/start")
    assert result["url"] == "https://example.test/article" and result["title"] == "Title"
    assert "Verified article" in result["text"] and "Example | 4" in result["text"]
    assert not any(word in result["text"] for word in ("secret", "Menu", "noise"))
    assert result["next_offset"] is None and result["untrusted"]
    assert len(calls) == 2


def test_redirect_to_metadata_is_rejected_before_second_socket(monkeypatch):
    calls = []

    def request(parsed, *a, **kw):
        dns(monkeypatch, "8.8.8.8" if not calls else "169.254.169.254")
        kw["resolve_address"](parsed)
        calls.append(parsed.hostname)
        return 302, {"location": "https://169.254.169.254/latest/meta-data"}, b""

    monkeypatch.setattr(web, "https_request", request)
    with pytest.raises(HTTPException):
        web.read("https://example.test")
    assert calls == ["example.test"]


def test_observed_links_are_bounded_and_never_fetched_automatically(monkeypatch):
    calls=[]
    html='<nav><a href="/menu">Menu</a></nav><main><p>Article</p><a href="/source#part">Source</a><a href="javascript:alert(1)">Bad</a><a href="http://example.test">HTTP</a>'+''.join(f'<a href="/more/{i}">More</a>' for i in range(100))+'</main>'
    def request(*a,**kw):calls.append(a);return 200,{'content-type':'text/html'},html.encode()
    monkeypatch.setattr(web,'https_request',request)
    value=web.read('https://example.test/article')
    assert len(calls)==1 and len(value['links'])==20
    assert value['links'][0]=='https://example.test/source'
    assert not any('menu' in link or link.startswith(('http:','javascript:')) for link in value['links'])


def test_pagination_is_complete_bounded_and_does_not_hide_truncation(monkeypatch):
    payload = ("0123456789 " * 1100).encode()
    monkeypatch.setattr(web, "https_request", lambda *a, **kw: (200, {"content-type": "text/plain"}, payload))
    chunks, offset = [], 0
    while offset is not None:
        result = web.read("https://example.test", offset)
        assert len(json.dumps(result, ensure_ascii=False)) < 16000
        chunks.append(result["text"])
        offset = result["next_offset"]
    assert "".join(chunks) == payload.decode().strip()
    with pytest.raises(HTTPException):
        web.read("https://example.test", 200000)
    monkeypatch.setattr(web, "MAX_TEXT", 100)
    assert web.read("https://example.test")["truncated"]


@pytest.mark.parametrize(
    "status,headers,payload",
    [
        (403, {"content-type": "text/html"}, b"private error"),
        (200, {"content-type": "application/pdf"}, b"binary"),
        (200, {"content-type": "text/html"}, b"<script>only_js()</script>"),
        (200, {"content-type": "text/html"}, b"<div>" * 129),
        (200, {"content-type": "text/html", "content-encoding": "gzip"}, b"compressed"),
    ],
)
def test_failures_are_explicit_and_do_not_leak_response_body(monkeypatch, status, headers, payload):
    monkeypatch.setattr(web, "https_request", lambda *a, **kw: (status, headers, payload))
    with pytest.raises(HTTPException) as error:
        web.read("https://example.test")
    assert "private error" not in str(error.value.detail)


def test_tool_schema_has_no_header_or_identity_override():
    spec = assistant_tools.TOOLS["lumen_web_read"]
    assert not spec["writes"] and spec["capability"] == "tasks"
    for args in (
        {"url": "https://example.test", "headers": {"Cookie": "secret"}},
        {"url": "https://example.test", "offset": -1},
    ):
        with pytest.raises(ValidationError):
            spec["model"].model_validate(args)


def test_worker_and_mcp_share_public_reader(monkeypatch):
    monkeypatch.setenv("LUMEN_NATIVE_MEMORY_TOOLS", "false")  # This worker fixture supplies structured decisions.
    from test_auth import account
    from server import task_execution, mcp

    client, user = account()

    def read(url, offset=0):
        return {"url": url, "text": "Unseen article fact 4781", "next_offset": None, "untrusted": True}

    monkeypatch.setattr(web, "read", read)
    response = client.post(
        "/api/tasks",
        json={
            "prompt": "Summarize https://example.test/article",
            "idempotency_key": str(uuid4()),
        },
    )
    assert response.status_code == 200, response.text
    task = response.json()
    rounds = []

    def respond(task, context, check, progress):
        rounds.append(context)
        if len(rounds) == 1:
            assert "lumen_web_read" in task["_service_protocol"]
            return json.dumps(
                {
                    "action": "tool",
                    "tool": "lumen_web_read",
                    "arguments": {"url": "https://example.test/article"},
                }
            )
        assert "Unseen article fact 4781" in context
        return json.dumps({"action": "answer", "text": "Verified: 4781. https://example.test/article"})

    monkeypatch.setattr(task_execution, "respond", respond)
    task_execution.execute(task["id"])
    result = client.get("/api/tasks/" + task["id"]).json()
    assert result["state"] == "completed" and "4781" in result["result"]
    calls = client.get("/api/tasks/" + task["id"] + "/tools").json()
    assert any(c["name"] == "lumen_web_read" and c["state"] == "completed" for c in calls)
    device = client.post("/api/devices", json={"name": "Web fixture", "capabilities": ["tasks"]}).json()
    from server.devices import token_user

    token = mcp.caller.set(token_user(device["token"]))
    try:
        assert any(t["name"] == "lumen_web_read" for t in mcp.lumen_server_tools())
        assert (
            "4781"
            in mcp.lumen_server_read("lumen_web_read", {"url": "https://example.test/article"})["result"][
                "text"
            ]
        )
        client.delete("/api/devices/" + device["id"])
        with pytest.raises(HTTPException):
            mcp.lumen_server_read("lumen_web_read", {"url": "https://example.test/article"})
    finally:
        mcp.caller.reset(token)
