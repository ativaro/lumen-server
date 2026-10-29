"""Provider-side search, bounded per page, with stable folder/UID cursors."""

import base64
import json
from datetime import date
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator
from fastapi import HTTPException
from . import mail_transport


class MailSearch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str = Field(default="", max_length=300)
    sender: str = Field(default="", max_length=254)
    recipient: str = Field(default="", max_length=254)
    after_date: date | None = None
    before_date: date | None = None
    status: Literal["any", "unread", "read"] = "any"
    flagged: bool = False
    folder: str | None = Field(default=None, max_length=1400)
    cursor: str | None = Field(default=None, max_length=2200)

    @model_validator(mode="after")
    def valid(self):
        if any(ord(c) < 32 for text in (self.query, self.sender, self.recipient) for c in text):
            raise ValueError("Ungültiger Suchtext.")
        if self.folder is not None:
            mail_transport.folder_name(self.folder)
        if self.after_date and self.before_date and self.after_date >= self.before_date:
            raise ValueError("Das Enddatum muss nach dem Startdatum liegen.")
        return self


def criteria(query, filters):
    keys = []
    for key, value in (("TEXT", query), ("FROM", filters.get("sender")), ("TO", filters.get("recipient"))):
        if value:
            if any(ord(c) < 32 for c in value):
                raise HTTPException(400, "Ungültiger Suchtext.")
            keys.extend(
                (key, b'"' + value.encode("utf-8").replace(b"\\", b"\\\\").replace(b'"', b'\\"') + b'"')
            )
    for key, name in (("SINCE", "after_date"), ("BEFORE", "before_date")):
        value = filters.get(name)
        if value:
            months = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
            keys.extend((key, f"{value.day:02d}-{months[value.month - 1]}-{value.year}"))
    status = filters.get("status")
    if status in ("read", "unread"):
        keys.append("SEEN" if status == "read" else "UNSEEN")
    if filters.get("flagged"):
        keys.append("FLAGGED")
    return keys


def search(target, cfg, options):
    resume = None
    if options.cursor:
        try:
            resume = json.loads(base64.urlsafe_b64decode(options.cursor + "=" * (-len(options.cursor) % 4)))
            if not isinstance(resume, list) or len(resume) != 3 or not isinstance(resume[0], str):
                raise ValueError()
            mail_transport.folder_name(resume[0])
            if resume[1] is not None and (type(resume[1]) is not int or not 2 <= resume[1] <= 4294967295):
                raise ValueError()
            if resume[2] is not None and (type(resume[2]) is not str or not resume[2].isdigit()):
                raise ValueError()
        except (ValueError, TypeError, UnicodeError):
            raise HTTPException(422, "Ungültige Suchseite.") from None
    with mail_transport.mail_client(
        target, cfg["username"], cfg["password"], **mail_transport.oauth_options(cfg)
    ) as client:
        listing = mail_transport.mailbox_folders(client)
        folders = sorted(
            [f["id"] for f in listing["folders"] if not options.folder or f["id"] == options.folder]
        )
        if resume and resume[0] not in folders:
            raise HTTPException(409, "Die Ordnerliste wurde geändert. Suche erneut starten.")
        start = folders.index(resume[0]) if resume else 0
        messages = []
        next_page = None
        for index in range(start, min(start + 5, len(folders))):
            folder = folders[index]
            page = mail_transport.inbox_page(
                client,
                folder=folder,
                before=resume[1] if resume and index == start else None,
                validity=resume[2] if resume and index == start else None,
                search=options.query,
                search_filters=options.model_dump(),
                batch_size=30 - len(messages),
            )
            messages.extend(page["messages"])
            next_page = (
                [folder, page["before"], page["validity"]]
                if page["before"]
                else [folders[index + 1], None, None]
                if index + 1 < len(folders)
                else None
            )
            if page["before"] or len(messages) >= 30:
                break
        return dict(
            messages=messages,
            next=base64.urlsafe_b64encode(json.dumps(next_page).encode()).decode().rstrip("=")
            if next_page
            else None,
            **listing,
        )
