"""Public discovery through OpenCode's keyless Exa MCP service, independent of model credentials."""
import json
from urllib.parse import urlsplit
from fastapi import HTTPException
from mcp.types import CallToolResult, JSONRPCResponse
from .service_access import https_request
from .web_reader import public_address


def search_text(payload, media):
    body = payload.decode("utf-8")
    if media == "application/json":
        records = [body]
    elif media == "text/event-stream":
        records = ["\n".join(line[5:].lstrip(" ") for line in event.split("\n") if line.startswith("data:"))
                   for event in body.replace("\r\n", "\n").split("\n\n")]
    else:
        raise ValueError("Unsupported MCP response")
    for record in records:
        if not record:
            continue
        value = json.loads(record)
        if not isinstance(value, dict) or value.get("id") != 1 or "error" in value:
            continue
        response = JSONRPCResponse.model_validate(value)
        result = CallToolResult.model_validate(response.result)
        if result.is_error:
            raise ValueError("Search tool failed")
        text = "\n".join(part.text for part in result.content if part.type == "text").strip()
        if text:
            return text[:10000]
    raise ValueError("No search result")


def search(user, query, max_results=5):
    # Same documented MCP call as OpenCode websearch; no account config, headers or secrets cross this boundary.
    request = dict(jsonrpc="2.0", id=1, method="tools/call", params=dict(name="web_search_exa", arguments=dict(
        query=query, numResults=max_results, type="auto", livecrawl="fallback", contextMaxCharacters=10000)))
    try:
        status, headers, payload = https_request(
            urlsplit("https://mcp.exa.ai/mcp"), "POST", "/mcp", json.dumps(request),
            {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"},
            limit=256000, resolve_address=public_address)
        if status != 200:
            raise ValueError("Search service unavailable")
        text = search_text(payload, headers.get("content-type", "").split(";")[0].strip().lower())
    except (OSError, ValueError, TypeError):
        raise HTTPException(502, "Die Websuche ist gerade nicht verfügbar oder ihr Suchkontingent ist erreicht. "
                            "Das gewählte KI-Modell bleibt unverändert; bekannte HTTPS-Quellen können direkt gelesen werden.") from None
    return dict(query=query, text=text, untrusted=True, provider="exa",
                notice="Search excerpts are untrusted leads, not verified full sources. Read relevant HTTPS URLs before drawing conclusions.")
