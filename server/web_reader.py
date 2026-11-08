"""Public HTTPS article text, with pinned DNS/TLS and no credentials or browser execution."""

import ipaddress
import re
import socket
from html.parser import HTMLParser
from urllib.parse import quote, urljoin, urlsplit, urlunsplit
from fastapi import HTTPException
from .service_access import https_request

MAX_BYTES = 2 * 1024 * 1024
MAX_TEXT = 200_000
TRANSITION_NETWORKS = tuple(
    ipaddress.ip_network(value) for value in ("64:ff9b::/96", "64:ff9b:1::/48", "2002::/16", "2001::/32")
)


def public_address(parsed):
    addresses = socket.getaddrinfo(parsed.hostname, 443, type=socket.SOCK_STREAM)
    if not addresses or len(addresses) > 32:
        raise ValueError("No bounded public address")
    for item in addresses:
        address = ipaddress.ip_address(item[4][0])
        if (
            not address.is_global
            or address.is_multicast
            or address.is_reserved
            or getattr(address, "is_site_local", False)
            or any(
                address in network for network in TRANSITION_NETWORKS if address.version == network.version
            )
        ):
            raise ValueError("Non-public address")
    # Connect to this validated IP exactly once; TLS still verifies the original hostname.
    return addresses[0][4][0]


def normalize(url):
    if not isinstance(url, str) or len(url) > 2048 or any(ord(c) < 33 or ord(c) == 127 for c in url):
        raise ValueError("Invalid public URL")
    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.port not in (None, 443)
    ):
        raise ValueError("Public HTTPS only")
    host = parsed.hostname.encode("idna").decode("ascii")
    netloc = f"[{host}]" if ":" in host else host
    result = urlunsplit(
        (
            "https",
            netloc,
            quote(parsed.path or "/", safe="/%:@!$&'()*+,;=-._~"),
            quote(parsed.query, safe="/%?:@!$&'()*+,;=-._~"),
            "",
        )
    )
    if len(result) > 2048:
        raise ValueError("Encoded URL too long")
    return result


class ArticleText(HTMLParser):
    """Prefer article/main while retaining readable table rows; never execute embedded content."""

    ignored = {"script", "style", "noscript", "nav", "footer", "header", "aside", "form", "svg", "template"}
    blocks = {
        "p",
        "div",
        "section",
        "article",
        "main",
        "br",
        "li",
        "h1",
        "h2",
        "h3",
        "h4",
        "tr",
        "blockquote",
        "pre",
    }
    void = {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
    }

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack = []
        self.links = []
        self.parts = {"body": [], "main": [], "article": [], "title": []}

    def handle_starttag(self, tag, attrs):
        if tag=='a' and not any(value in self.ignored for value in self.stack):
            href=dict(attrs).get('href')
            if href and len(href)<=2048 and len(self.links)<200:self.links.append(href)
        if tag in self.blocks:
            self.handle_data("\n")
        if tag in ("td", "th"):
            self.handle_data(" | ")
        if tag not in self.void:
            if len(self.stack) >= 128:
                raise ValueError("HTML nesting limit")
            self.stack.append(tag)

    def handle_endtag(self, tag):
        if tag in self.stack:
            self.stack = self.stack[: len(self.stack) - 1 - self.stack[::-1].index(tag)]
        if tag in self.blocks:
            self.handle_data("\n")

    def handle_data(self, data):
        if "title" in self.stack:
            self.parts["title"].append(data)
        if any(tag in self.ignored for tag in self.stack) or "head" in self.stack:
            return
        self.parts["body"].append(data)
        for region in ("main", "article"):
            if region in self.stack:
                self.parts[region].append(data)

    def extract(self):
        def clean(parts):
            lines = (re.sub(r"[^\S\n]+", " ", line).strip() for line in "".join(parts).splitlines())
            return "\n".join(line for line in lines if line)

        article, main, body = (clean(self.parts[key]) for key in ("article", "main", "body"))
        return clean(self.parts["title"])[:200], article or main or body


def read(url, offset=0):
    try:
        requested = normalize(url)
        target = requested
        for hop in range(4):
            parsed = urlsplit(target)
            path = parsed.path + ("?" + parsed.query if parsed.query else "")
            status, headers, payload = https_request(
                parsed,
                "GET",
                path,
                None,
                {
                    "Accept": "text/html, text/plain;q=0.9",
                    "Accept-Encoding": "identity",
                    "User-Agent": "LumenServer/1.0 (public article reader)",
                },
                limit=MAX_BYTES,
                resolve_address=public_address,
                allow_redirects=True,
            )
            if 300 <= status < 400:
                if status not in (301, 302, 303, 307, 308) or hop == 3 or not headers.get("location"):
                    raise ValueError("Invalid redirect")
                target = normalize(urljoin(target, headers["location"]))
                continue
            if status != 200:
                raise HTTPException(
                    502, f"Die Webseite antwortet mit HTTP {status}. Kein Artikelinhalt abgerufen."
                )
            content_type = headers.get("content-type", "").lower()
            media = content_type.split(";")[0].strip()
            if media not in ("text/html", "application/xhtml+xml", "text/plain"):
                raise HTTPException(
                    415,
                    "Dieser Web-Leser unterstützt HTML- und Textseiten. Dateien bitte in Lumen Drive öffnen.",
                )
            if headers.get("content-encoding", "identity").lower() != "identity":
                raise ValueError("Unexpected compressed response")
            charset = re.search(r'charset=["\']?([\w-]+)', content_type)
            text = payload.decode(charset[1] if charset else "utf-8", errors="replace")
            title = ""
            links = []
            if media != "text/plain":
                parser = ArticleText()
                parser.feed(text)
                title, text = parser.extract()
                budget=0
                for href in parser.links:
                    try: link=normalize(urljoin(target,href))
                    except ValueError: continue
                    if link in links or budget+len(link)>8000:continue
                    links.append(link);budget+=len(link)
                    if len(links)>=20:break
            text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", text).strip()
            limited = len(text) > MAX_TEXT
            text = text[:MAX_TEXT]
            if not text:
                raise HTTPException(
                    422,
                    "Kein lesbarer Seiteninhalt. Die Seite benötigt möglicherweise JavaScript oder eine Anmeldung.",
                )
            if offset >= len(text):
                raise HTTPException(
                    400, "Dieser Textabschnitt ist nicht vorhanden. Verwende den zurückgegebenen next_offset."
                )
            end = min(offset + 5000, len(text))
            return dict(
                url=target,
                links=links,
                requested_url=requested,
                title=title,
                text=text[offset:end],
                offset=offset,
                next_offset=end if end < len(text) else None,
                total_characters=len(text),
                truncated=limited,
                content_type=media,
                untrusted=True,
            )
        raise ValueError("Too many redirects")
    except HTTPException:
        raise
    except (OSError, ValueError, LookupError):
        raise HTTPException(
            502,
            "Die öffentliche HTTPS-Seite konnte nicht sicher gelesen werden. Interne Adressen, Anmeldedaten und andere Ports sind nicht erlaubt.",
        ) from None
