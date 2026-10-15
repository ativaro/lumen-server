"""Explicit template copies and one daily note per personal library/date."""
from datetime import date, datetime
import re
from typing import Literal
from uuid import UUID, uuid4
from fastapi import Depends, HTTPException, Query
from pydantic import BaseModel, Field
from .auth import current_user
from .db import connection
from . import note_tags

BUILTINS = {
    'project': ('Projekt', '## Ziel\n\n\n## Nächste Schritte\n\n- [ ] \n\n## Quellen\n\n'),
    'meeting': ('Besprechung', 'Datum: {{date}} · {{time}}\n\n## Ergebnisse\n\n\n## Aufgaben\n\n- [ ] \n'),
}


def render_template(text, title, now):
    title = ' '.join(title.split()).strip()
    if not title:
        raise HTTPException(422, 'Bitte einen Titel eingeben.')
    values = {'title': title, 'date': now.date().isoformat(), 'time': now.strftime('%H:%M')}
    text = re.sub(r'\{\{\s*(title|date|time)\s*\}\}', lambda m: values[m[1]], text)
    front = note_tags.FRONT.match(text)
    prefix = front[0] if front else ''
    body = text[len(prefix):].lstrip('\n')
    match = re.match(r'^# [^\n]*(?:\n|$)', body)
    if match:
        body = body[match.end():].lstrip('\n')
    result = prefix + '# ' + title + '\n\n' + body
    if len(result) > 200000:
        raise HTTPException(413, 'Die Vorlage ist zu groß.')
    return {'title': title, 'body': result}


def templates(q: str = Query(default='', max_length=200), user=Depends(current_user)):
    with connection(user['id']) as db:
        rows = db.execute("""SELECT id,title,revision FROM documents WHERE kind='note' AND NOT deleted
          AND (collection='Vorlagen' OR collection LIKE 'Vorlagen/%%') AND strpos(lower(title),lower(%s))>0
          ORDER BY title,id LIMIT 100""", (q,)).fetchall()
    return [{'key': key, 'title': value[0], 'id': None, 'revision': None} for key, value in BUILTINS.items()] + [dict(row, key=str(row['id'])) for row in rows]


class TemplateDraft(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    now: datetime
    builtin: Literal['project', 'meeting'] | None = None
    source_id: UUID | None = None
    revision: int | None = Field(default=None, ge=1)


def template_draft(body: TemplateDraft, user=Depends(current_user)):
    if bool(body.builtin) == bool(body.source_id):
        raise HTTPException(422, 'Bitte genau eine Vorlage wählen.')
    if body.builtin:
        text = BUILTINS[body.builtin][1]
    else:
        with connection(user['id']) as db:
            row = db.execute("SELECT body,revision FROM documents WHERE id=%s AND kind='note' AND NOT deleted", (body.source_id,)).fetchone()
        if not row:
            raise HTTPException(404, 'Vorlage nicht gefunden.')
        if row['revision'] != body.revision:
            raise HTTPException(409, 'Die Vorlage wurde geändert. Bitte erneut auswählen.')
        text = row['body']
    return render_template(text, body.title, body.now)


class DailyNote(BaseModel):
    day: date


def daily_note(body: DailyNote, user=Depends(current_user)):
    from .content import personal_storage, event, public_document
    from .memory_lifecycle import lock
    from .mobile_devices import lock as lock_mobile
    storage = personal_storage(user)
    day = body.day.isoformat()
    path = 'Journal/' + day + '.md'
    with connection(user['id']) as db:
        lock_mobile(db, user, 'notes')
        lock(db, storage)
        row = db.execute("SELECT * FROM documents WHERE workspace_id=%s AND kind='note' AND NOT deleted AND note_path=%s", (storage, path)).fetchone()
        if row:
            return public_document({**note_tags.annotated(row), "can_write": True})
        row = db.execute("""INSERT INTO documents(id,workspace_id,author_id,kind,title,body,note_path)
          VALUES(%s,%s,%s,'note',%s,%s,%s) RETURNING *""", (uuid4(), storage, user['id'], day,
          '# ' + day + '\n\n## Heute wichtig\n\n- [ ] \n\n## Notizen\n\n', path)).fetchone()
        event(db, storage, 'document.changed', {'id': str(row['id']), 'kind': 'note', 'revision': 1})
    return public_document({**note_tags.annotated(row), "can_write": True})


def register(router):
    router.add_api_route("/note-templates", templates, methods=["GET"])
    router.add_api_route("/note-drafts/template", template_draft, methods=["POST"])
    router.add_api_route("/notes/daily", daily_note, methods=["POST"])
