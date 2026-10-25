"""Explicit PDF recipes; one offline export and an immutable personal Drive result."""

import asyncio
import hashlib
import json
import tempfile
import threading
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator
from psycopg.types.json import Jsonb
from psycopg.errors import UniqueViolation
from starlette.concurrency import run_in_threadpool

from .auth import current_user
from .content import personal_owner
from .db import connection
from .files import FolderName

router = APIRouter(prefix="/api/drive/documents")


class PDFSource(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: UUID
    revision: int = Field(ge=1)


class PDFPage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: int = Field(ge=0, le=19)
    page: int = Field(ge=1, le=2000)
    rotation: Literal[0, 90, 180, 270] = 0
    boxes: list[
        tuple[
            Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)],
            Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)],
            Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)],
            Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)],
        ]
    ] = Field(default_factory=list, max_length=100)


class ExportPlan(FolderName):
    model_config = ConfigDict(extra="forbid")
    sources: list[PDFSource] = Field(min_length=1, max_length=20)
    pages: list[PDFPage] = Field(min_length=1, max_length=2000)
    ocr: bool = False
    dpi: Literal[150, 200, 300] = 200

    @model_validator(mode="after")
    def recipe(self):
        if not self.name.lower().endswith(".pdf") or len({s.id for s in self.sources}) != len(self.sources):
            raise ValueError("Neuen PDF-Dateinamen und eindeutige Quellen wählen.")
        if sum(len(p.boxes) for p in self.pages) > 10000:
            raise ValueError("Maximal 10.000 Schwärzungsbereiche.")
        if any(
            p.source >= len(self.sources) or any(b[0] >= b[2] or b[1] >= b[3] for b in p.boxes)
            for p in self.pages
        ):
            raise ValueError("Ungültige Quelle oder Schwärzung.")
        return self


class Export(ExportPlan):
    operation_id: UUID


def export(body, user, check=lambda: None):
    from .compose_pdf_jobs import scratch
    from .compose_pdf_process import run
    from .files import (
        file_record,
        locked_user_file,
        open_content,
        immutable_file,
        public_file,
        mobile_folder_access,
    )
    from .resource_text import capability
    from .source_stream import verified_copy
    from .document_index import mobile_lock

    fingerprint = hashlib.sha256(
        json.dumps(body.model_dump(mode="json", exclude={"operation_id"}), sort_keys=True).encode()
    ).hexdigest()
    with connection(user["id"]) as db:
        mobile_lock(db, user)
        old = db.execute(
            "SELECT * FROM document_exports WHERE operation_id=%s", (body.operation_id,)
        ).fetchone()
        if old:
            if old["request_hash"] != fingerprint:
                raise HTTPException(409, "Diese Exportkennung gehört zu anderen Einstellungen.")
            row = file_record(old["file_id"], user)
            return dict(file=public_file(row), report=old["report"])
    rows = [file_record(s.id, user) for s in body.sources]
    if any(
        not r["current"]
        or r["trashed"]
        or r["purpose"] != "user"
        or r["revision"] != s.revision
        or capability(r)["format"] != "pdf"
        for s, r in zip(body.sources, rows)
    ):
        raise HTTPException(409, "Bitte aktuelle PDF-Originale auswählen.")
    with connection(user["id"]) as db:
        for row in rows:
            mobile_folder_access(db, user, row["data_owner"], row["folder_id"])
    if sum(r["size"] for r in rows) > 64 * 1024**2:
        raise HTTPException(413, "Die PDF-Auswahl ist auf insgesamt 64 MiB begrenzt.")
    with connection() as slot:
        if not slot.execute(
            "SELECT pg_try_advisory_xact_lock(hashtextextended('compose-pdf-worker',0)) AS ok"
        ).fetchone()["ok"]:
            raise HTTPException(503, "Ein PDF-Auftrag läuft bereits. Bitte später erneut versuchen.")
        try:
            directory = scratch()
        except RuntimeError:
            raise HTTPException(
                503, "Für Dokumentwerkzeuge fehlt ein separater Verarbeitungsbereich."
            ) from None
        with tempfile.TemporaryDirectory(prefix="lumen-drive-pdf-", dir=directory) as folder:
            paths = []
            for index, row in enumerate(rows):
                check()
                path = Path(folder) / f"input{index}.pdf"
                with open_content(row["id"]) as original, path.open("xb") as pinned:
                    try:
                        verified_copy(original, pinned, row, directory, check)
                    except ValueError:
                        raise HTTPException(
                            409, "Die PDF-Quelle stimmt nicht mehr mit dieser Fassung überein."
                        ) from None
                    except OSError:
                        raise HTTPException(
                            503,
                            "Der Verarbeitungsbereich ist nicht erreichbar oder hat zu wenig freien Speicher.",
                        ) from None
                paths.append(path)
            try:
                result = run(
                    "export",
                    paths,
                    folder,
                    check,
                    pages=[p.model_dump() for p in body.pages],
                    ocr=body.ocr,
                    dpi=body.dpi,
                )
            except (ValueError, TimeoutError, OSError):
                raise HTTPException(
                    422,
                    "PDF-Export oder sichere Verarbeitung nicht möglich. Es wurde kein Original geändert.",
                ) from None
            check()
            with connection(user["id"]) as db:
                mobile_lock(db, user)
                # Match Drive writes' owner-lock order before locking merged source rows.
                for scope in sorted({str(r["data_owner"]) for r in rows} | {str(personal_owner(user))}):
                    db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (scope,))
                for source in sorted(body.sources, key=lambda s: str(s.id)):
                    locked_user_file(db, source.id, user, source.revision)
                check()
                try:
                    saved = immutable_file(
                        body.operation_id,
                        personal_owner(user),
                        user,
                        body.name,
                        result["pdf"],
                        "application/pdf",
                        saved_from=body.sources[0].id,
                        transaction=db,
                        require_dedicated=True,
                    )
                except UniqueViolation:
                    raise HTTPException(
                        409, "Eine Datei mit diesem Namen existiert bereits. Bitte einen neuen Namen wählen."
                    ) from None
                db.execute(
                    """INSERT INTO document_exports(operation_id,user_id,request_hash,file_id,report)
                    VALUES(%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                    (body.operation_id, user["id"], fingerprint, saved["id"], Jsonb(result["report"])),
                )
                mobile_lock(db, user)
                return dict(file=public_file({**saved, "can_write": True}), report=result["report"])


@router.post("/export")
async def create(request: Request, body: Export, user=Depends(current_user)):
    stopped = threading.Event()

    def check():
        if stopped.is_set():
            raise HTTPException(499, "PDF-Export abgebrochen.")

    async def disconnect():
        while True:
            if await request.is_disconnected():
                stopped.set()
                return
            await asyncio.sleep(0.25)

    watcher = asyncio.create_task(disconnect())
    try:
        return await run_in_threadpool(export, body, user, check)
    finally:
        stopped.set()
        watcher.cancel()
        try:
            await watcher
        except asyncio.CancelledError:
            pass
