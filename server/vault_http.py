"""One approved, bounded HTTP/RPC plan. Credentials and sessions are never persisted."""

import base64
from http.cookiejar import CookieJar, DefaultCookiePolicy
import http.client
import json
import re
import time
from typing import Literal
from urllib.parse import quote

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator
from . import service_access

MISSING = object()


def inject(value, username, password, depth=0):
    if depth > 24:
        raise ValueError("JSON nesting limit")
    if isinstance(value, dict):
        if "$vault" in value:
            if set(value) != {"$vault"} or value["$vault"] not in ("username", "password"):
                raise ValueError("Invalid credential placeholder")
            return username if value["$vault"] == "username" else password
        return {k: inject(v, username, password, depth + 1) for k, v in value.items()}
    if isinstance(value, list):
        return [inject(v, username, password, depth + 1) for v in value]
    return value


class Expectation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pointer: str = Field(pattern=r"^/(?:[^~]|~[01])*$", max_length=512)
    equals: str | bool | int | float | None


class Step(BaseModel):
    model_config = ConfigDict(extra="forbid")
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE"]
    path: str = Field(min_length=1, max_length=500)
    body: dict | list | None = None
    capture_token: str | None = Field(default=None, pattern=r"^/(?:[^~]|~[01])*$", max_length=512)
    expect: Expectation | None = None

    @model_validator(mode="after")
    def bounded(self):
        service_access.Operation(id="http", title="HTTP", method=self.method, path=self.path)
        if self.method == "GET" and self.body is not None:
            raise ValueError("GET has no body")
        inject(self.body, "username", "password")
        return self


class Plan(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["http"] = "http"
    requests: list[Step] = Field(min_length=1, max_length=12)

    @model_validator(mode="after")
    def bounded(self):
        if len(json.dumps(self.model_dump(), ensure_ascii=False).encode()) > 32768:
            raise ValueError("Plan exceeds 32 KiB")
        return self


# Keep the embedded tool schema self-contained; nested $defs resolve at the decision root.
STEP_SCHEMA = Step.model_json_schema()
STEP_SCHEMA["properties"]["expect"] = {
    "anyOf": [Expectation.model_json_schema(), {"type": "null"}],
    "default": None,
}
STEP_SCHEMA.pop("$defs", None)


def credentials(value, expected_origin):
    allowed = {"origin", "auth", "username", "password"}
    if not isinstance(value, dict) or set(value) - {"allow_plaintext"} != allowed:
        raise ValueError("Invalid login envelope")
    if any(not isinstance(value[k], str) or len(value[k].encode()) > 4096 for k in allowed):
        raise ValueError("Invalid login field")
    if value["origin"] != expected_origin or value["auth"] != "login" or not value["password"]:
        raise ValueError("Login changed")
    if expected_origin.startswith("http:") and value.get("allow_plaintext") is not True:
        raise ValueError("Plaintext consent required")
    return value


def contains_secret(value, secrets):
    text = (
        value.decode(errors="replace") if isinstance(value, bytes) else json.dumps(value, ensure_ascii=False)
    )
    for secret in secrets:
        if secret and any(
            s in text
            for s in (
                secret,
                base64.b64encode(secret.encode()).decode(),
                secret.encode().hex(),
                quote(secret, safe=""),
                json.dumps(secret, ensure_ascii=True)[1:-1],
            )
        ):
            return True
    return False


def credential_fields(value, depth=0):
    if depth > 24:
        return True
    if isinstance(value, dict):
        for key, child in value.items():
            name = re.sub(r"[-_]", "", key).lower()
            if (
                name.endswith(("token", "secret", "password"))
                or name in {"authorization", "cookie", "setcookie", "credentials", "apikey", "privatekey"}
                or credential_fields(child, depth + 1)
            ):
                return True
    elif isinstance(value, list):
        return any(credential_fields(child, depth + 1) for child in value)
    return False


def pointer(value, path):
    for part in path[1:].split("/"):
        part = part.replace("~1", "/").replace("~0", "~")
        if isinstance(value, dict):
            value = value.get(part, MISSING)
        elif isinstance(value, list) and re.fullmatch(r"0|[1-9][0-9]*", part) and int(part) < len(value):
            value = value[int(part)]
        else:
            return MISSING
    return value


def send_plan(cfg, action, check):
    plan = Plan.model_validate(action)
    jar = CookieJar(policy=DefaultCookiePolicy(strict_ns_domain=DefaultCookiePolicy.DomainStrict))
    username, password = cfg["username"], cfg["password"]
    known = {username, password}
    bearer = ""
    steps = []
    remaining = 1024 * 1024
    deadline = time.monotonic() + 60
    try:
        parsed = service_access.origin(cfg["origin"], allow_http=True)
        address = service_access.resolve(parsed)
        for step in plan.requests:
            check()
            if time.monotonic() >= deadline:
                raise TimeoutError("Plan deadline exceeded")
            parsed = service_access.origin(cfg["origin"], allow_http=True)
            if contains_secret(step.path, known):
                raise ValueError("Secret in URL")
            body = inject(step.body, username, password)
            data = None if body is None else json.dumps(body, ensure_ascii=False).encode()
            if data is not None and len(data) > 32768:
                raise ValueError("Expanded body too large")
            headers = {
                "Accept": "application/json",
                "Accept-Encoding": "identity",
                "Content-Type": "application/json",
            }
            if bearer:
                headers["Authorization"] = "Bearer " + bearer
            status, response_headers, payload = service_access.https_request(
                parsed,
                step.method,
                step.path,
                data,
                headers,
                allow_http=cfg.get("allow_plaintext") is True,
                cookie_jar=jar,
                limit=remaining,
                resolve_address=lambda _: address,
            )
            remaining -= len(payload)
            known.update(c.value for c in jar)
            if len(known) > 256 or response_headers.get("content-encoding", "identity").lower() != "identity":
                raise ValueError("Session or response limit")
            used = body != step.body
            result = dict(http_status=status, untrusted_content=True)
            # Authentication responses and cookies are connector state, never model context.
            if used or step.capture_token or contains_secret(payload, known):
                result.update(response_withheld=True, authentication_verified=False)
            else:
                if payload and "json" not in response_headers.get("content-type", "").lower():
                    raise ValueError("Expected JSON")
                result["data"] = json.loads(payload) if payload else None
                if contains_secret(result["data"], known) or credential_fields(result["data"]):
                    result.pop("data")
                    result["response_withheld"] = True
            steps.append(result)
            if not 200 <= status < 300:
                return dict(steps=steps, http_status=status, untrusted_content=True)
            if payload and "json" in response_headers.get("content-type", "").lower():
                decoded = json.loads(payload)
                replies = decoded if isinstance(decoded, list) else [decoded]
                if any(
                    isinstance(reply, dict)
                    and reply.get("jsonrpc") == "2.0"
                    and reply.get("error") is not None
                    for reply in replies
                ):
                    result["protocol_error"] = True
                    return dict(steps=steps, error="rpc_error", untrusted_content=True)
            if step.expect:
                actual = pointer(json.loads(payload), step.expect.pointer)
                if type(actual) is not type(step.expect.equals) or actual != step.expect.equals:
                    result["expectation_met"] = False
                    return dict(steps=steps, error="response_check_failed", untrusted_content=True)
                result["expectation_met"] = True
            if step.capture_token:
                bearer = pointer(json.loads(payload), step.capture_token)
                if not isinstance(bearer, str) or not re.fullmatch(r"[\x21-\x7e]{1,4096}", bearer):
                    raise ValueError("Token not found")
                known.add(bearer)
                result["token_stored"] = True
        return dict(steps=steps, http_status=steps[-1]["http_status"], untrusted_content=True)
    except (OSError, ValueError, RecursionError, KeyError, http.client.HTTPException, HTTPException):
        # Preserve partial receipts; neither the connector nor the model may replay this plan.
        return dict(
            steps=steps,
            uncertain=any(s.method != "GET" for s in plan.requests),
            error="plan_stopped",
            untrusted_content=True,
        )
    finally:
        jar.clear()
        known.clear()
