"""Stable, private mail references; message bodies remain at the mail provider."""

from datetime import datetime
from typing import Literal
from uuid import UUID, uuid5

from fastapi import Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, field_validator
from psycopg.types.json import Jsonb

from .auth import current_user
from .db import connection
from .inbox import owned, read_mail, task_lock



def metadata(row):
    return dict(
        row["metadata"],
        reference_id=row["id"],
        account_id=row["account_id"],
        folder=row["folder"],
        uid=row["uid"],
        validity=str(row["validity"]),
        favorite=row["favorite"],
        snoozed_until=row["snoozed_until"],
        followup_at=row["followup_at"],
        wait_for_reply=row["wait_for_reply"],
        reference_revision=row["revision"],
    )


def remember_result(db, account, user, result):
    candidates = result.get("messages", []) if "messages" in result else [result] if "uid" in result else []
    for item in candidates:
        identity = uuid5(
            account["id"], item.get("folder", "INBOX") + ":" + str(item["validity"]) + ":" + str(item["uid"])
        )
        headers = {
            key: item[key]
            for key in (
                "subject",
                "sender",
                "sent",
                "to",
                "cc",
                "reply_to",
                "message_id",
                "in_reply_to",
                "references",
                "unread",
                "external_images",
            )
            if key in item
        }
        row = db.execute(
            """INSERT INTO inbox_message_states(id,owner_id,account_id,folder,validity,uid,metadata,favorite)
               VALUES(%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(account_id,folder,validity,uid) DO UPDATE
               SET metadata=inbox_message_states.metadata||excluded.metadata,favorite=CASE WHEN %s THEN excluded.favorite ELSE inbox_message_states.favorite END,updated=now(),
                   revision=inbox_message_states.revision+CASE WHEN (inbox_message_states.metadata<>(inbox_message_states.metadata||excluded.metadata) OR (%s AND inbox_message_states.favorite<>excluded.favorite)) THEN 1 ELSE 0 END
               RETURNING *""",
            (
                identity,
                user["id"],
                account["id"],
                item.get("folder", "INBOX"),
                int(item["validity"]),
                item["uid"],
                Jsonb(headers),
                item.get("favorite", False),
                "favorite" in item,
                "favorite" in item,
            ),
        ).fetchone()
        item.update(
            {
                k: v
                for k, v in metadata(row).items()
                if k
                not in (
                    "subject",
                    "sender",
                    "sent",
                    "to",
                    "cc",
                    "reply_to",
                    "message_id",
                    "in_reply_to",
                    "references",
                    "unread",
                )
            }
        )
    return result


def reference(db, identity, user, *, available=True):
    task_lock(db, user)
    row = db.execute("SELECT * FROM inbox_message_states WHERE id=%s", (identity,)).fetchone()
    if not row:
        raise HTTPException(404, "Originalnachricht nicht gefunden.")
    owned(db, row["account_id"], user)
    from .inbox_sync import valid_reference
    if available:
        valid_reference(db,row)
    return row


class OrganizationEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=1)
    favorite: bool | None = None
    snoozed_until: datetime | None = None
    followup_at: datetime | None = None
    labels: list[str] | None = Field(default=None,max_length=20)
    wait_for_reply: bool | None = None

    @field_validator('labels')
    @classmethod
    def label_names(cls,values):
        if values is None:
            return values
        if any(not value.strip() or len(value)>100 or any(ord(c)<32 for c in value) for value in values):
            raise ValueError('Ungültiges Label.')
        names=[value.strip() for value in values]
        if len({value.casefold() for value in names})!=len(names):
            raise ValueError('Labels doppelt angegeben.')
        return names

    @field_validator("snoozed_until", "followup_at")
    @classmethod
    def aware(cls, value):
        if value is not None and value.tzinfo is None:
            raise ValueError("Zeitzone erforderlich.")
        return value




def message(identity: UUID, user=Depends(current_user)):
    with connection(user["id"]) as db:
        row = reference(db, identity, user)
    return read_mail(row["account_id"], user, uid=row["uid"], validity=row["validity"], folder=row["folder"])


def organize(identity: UUID, body: OrganizationEdit, user=Depends(current_user)):
    fields = body.model_fields_set - {"revision"}
    if not fields or any(getattr(body, key) is None for key in fields & {"favorite", "wait_for_reply","labels"}):
        raise HTTPException(422, "Wähle eine gültige Nachrichtenaktion.")
    with connection(user["id"]) as db:
        row = reference(db, identity, user)
        values = {
            key: getattr(body, key) if key in fields else row[key]
            for key in ("favorite", "snoozed_until", "followup_at", "wait_for_reply")
        }
        changed = db.execute(
            """UPDATE inbox_message_states SET favorite=%s,snoozed_until=%s,followup_at=%s,wait_for_reply=%s,metadata=metadata||%s,
               revision=revision+1,updated=now() WHERE id=%s AND revision=%s RETURNING *""",
            (*values.values(),Jsonb(dict(labels=body.labels) if "labels" in fields else {}), identity, body.revision),
        ).fetchone()
        if not changed:
            raise HTTPException(409, "Nachricht inzwischen geändert. Bitte neu laden.")
        return metadata(changed)


def organized(
    view: Literal["favorites", "later", "waiting","label"], after: UUID | None = None,label: str | None = Query(default=None,max_length=100), user=Depends(current_user)
):
    if view=="label" and not label:
        raise HTTPException(422,"Ein Label auswählen.")
    predicate = {
        "label":"coalesce(m.metadata->'labels','[]'::jsonb) ? %s",
        "favorites": "m.favorite",
        "later": "m.snoozed_until IS NOT NULL",
        "waiting": "m.wait_for_reply",
    }[view]
    with connection(user["id"]) as db:
        task_lock(db, user)
        rows = db.execute(
            """SELECT m.* FROM inbox_message_states m JOIN mail_accounts a ON a.id=m.account_id
               WHERE NOT a.revoked AND """
            + predicate
            + """
               AND (%s::uuid IS NULL OR m.id>%s) ORDER BY m.id LIMIT 201""",
            ((label,after,after) if view=="label" else (after,after)),
        ).fetchall()
        return dict(
            items=[metadata(r) for r in rows[:200]], next=rows[199]["id"] if len(rows) > 200 else None
        )




def thread(identity: UUID, user=Depends(current_user)):
    """RFC 5322 links within one permitted account; never merge by subject."""
    with connection(user["id"]) as db:
        seed = reference(db, identity, user)
        rows = db.execute(
            r"""
          WITH RECURSIVE snapshots AS MATERIALIZED (
            SELECT account_id,folder,validity,checked_at,uids || '{}'::jsonb AS uids
            FROM inbox_sync_folders WHERE account_id=%s
          ), source AS MATERIALIZED (
            SELECT m.id,m.metadata||jsonb_build_object('reference_id',m.id,'account_id',m.account_id,
              'folder',m.folder,'uid',m.uid,'validity',m.validity::text,'reference_revision',m.revision) AS item,
              ARRAY(SELECT r[1] FROM regexp_matches(concat_ws(' ',m.metadata->>'message_id',m.metadata->>'in_reply_to',m.metadata->>'references'),
                '(<[^<>[:space:]]+@[^<>[:space:]]+>)','g') r)||ARRAY['source:'||m.id::text] AS links
            FROM inbox_message_states m LEFT JOIN snapshots snap ON snap.account_id=m.account_id AND snap.folder=m.folder
            LEFT JOIN inbox_sync_state sync ON sync.account_id=m.account_id
            WHERE m.account_id=%s AND (
              m.updated>coalesce(snap.checked_at,'infinity'::timestamptz)
              OR (((snap.validity IS NULL AND snap.checked_at IS NULL) OR snap.validity=m.validity)
              AND (snap.uids IS NULL OR snap.uids ? m.uid::text))
            ) AND (sync.discovered IS NULL OR sync.folders_truncated OR snap.folder IS NOT NULL)
            UNION ALL
            SELECT d.id,jsonb_build_object('reference_id',d.id,'draft_id',d.id,'account_id',d.account_id,
              'subject',d.subject,'sender',a.address,'to',(SELECT string_agg(value,', ') FROM jsonb_array_elements_text(d.recipients)),'sent',coalesce(d.started,d.created)::text,
              'state',d.state,'message_id','<'||d.id::text||'@lumen.invalid>'),
              ARRAY(SELECT r[1] FROM regexp_matches(concat_ws(' ',d.details->>'in_reply_to',d.details->>'references'),
                '(<[^<>[:space:]]+@[^<>[:space:]]+>)','g') r)||ARRAY['<'||d.id::text||'@lumen.invalid>','source:'||(d.details->>'source_id')]
            FROM mail_drafts d JOIN mail_accounts a ON a.id=d.account_id
            WHERE d.account_id=%s AND d.state IN ('accepted','uncertain')
          ), linked AS (
            SELECT id,links FROM source WHERE id=%s
            UNION
            SELECT s.id,s.links FROM source s JOIN linked l ON s.links&&l.links
          )
          SELECT item FROM (
          SELECT DISTINCT ON(coalesce(nullif(s.item->>'message_id',''),s.id::text)) s.id,s.item
          FROM source s JOIN linked l ON l.id=s.id
          ORDER BY coalesce(nullif(s.item->>'message_id',''),s.id::text),(s.id=%s) DESC,(s.item ? 'draft_id'),s.id
          ) unique_messages ORDER BY (id=%s) DESC,id LIMIT 101
        """,
            (seed["account_id"],seed["account_id"], seed["account_id"], identity, identity, identity),
        ).fetchall()
        items = [r["item"] for r in rows[:100]]
        from email.utils import parsedate_to_datetime

        def time(item):
            value = item.get("sent", "")
            try:
                return datetime.fromisoformat(value).timestamp()
            except (ValueError, TypeError):
                try:
                    return parsedate_to_datetime(value).timestamp()
                except (ValueError, TypeError, OverflowError):
                    return 0

        items.sort(key=lambda item: (time(item), str(item["reference_id"])))
        from .inbox_sync import public as sync_public
        state=db.execute("SELECT * FROM inbox_sync_state WHERE account_id=%s",(seed["account_id"],)).fetchone()
        return dict(items=items, truncated=len(rows) > 100, coverage="complete" if sync_public(state,db)["complete"] else "known_headers")


def labels(account:UUID|None=None,user=Depends(current_user)):
    with connection(user['id']) as db:
        task_lock(db,user)
        if account:
            owned(db,account,user)
        rows=db.execute("""SELECT label,count(*) n FROM inbox_message_states m JOIN mail_accounts a ON a.id=m.account_id
           CROSS JOIN LATERAL jsonb_array_elements_text(m.metadata->'labels') label
           WHERE NOT a.revoked AND (%s::uuid IS NULL OR m.account_id=%s) GROUP BY label ORDER BY label LIMIT 201""",(account,account)).fetchall()
        return dict(items=[dict(name=row['label'],count=row['n']) for row in rows[:200]],limited=len(rows)>200)
