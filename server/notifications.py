"""One user's Lumen inbox, shared by web and paired devices. No foreign-app ingestion."""

from datetime import date, datetime, timezone
from uuid import UUID
from typing import Literal, get_args
from pydantic import BaseModel, Field, ConfigDict, model_validator
from .content import event
from psycopg.types.json import Jsonb

Kind = Literal['message', 'result', 'question', 'decision', 'suggestion', 'problem', 'reminder']


class Origin(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal[
        "task", "service_call", "project", "code_run", "file", "note", "inbox_message", "calendar_event", "inbox_task"
    ]
    id: UUID
    item_id: UUID | None = None
    occurrence: str | None = Field(default=None,max_length=80)
    due: datetime | None = None
    event_revision: int | None = Field(default=None,ge=1,strict=True)
    starts_at: datetime | None = None

    @model_validator(mode="after")
    def project_item(self):
        if self.item_id and self.kind not in ("project", "calendar_event"):
            raise ValueError("Die Unterreferenz ist für diese Quelle nicht zulässig.")
        if self.kind=='calendar_event':
            if not self.item_id or not self.occurrence or not self.due or self.due.tzinfo is None or not self.event_revision or not self.starts_at or self.starts_at.tzinfo is None or self.due>=self.starts_at:
                raise ValueError('Kalendererinnerungen brauchen Termin, Vorkommen und genaue Fälligkeit.')
            from .calendar_recurrence import occurrence_key
            point=date.fromisoformat(self.occurrence) if len(self.occurrence)==10 else datetime.fromisoformat(self.occurrence)
            if isinstance(point,datetime) and point.tzinfo is None:
                raise ValueError('Zeitzone erforderlich.')
            self.occurrence=occurrence_key(point)
        elif self.occurrence is not None or self.due is not None or self.event_revision is not None or self.starts_at is not None:
            raise ValueError('Kalenderzeit nur für Kalenderquellen.')
        return self


def publish(db, user_id, storage, title, body='', *, kind: Kind = 'message', key=None,
            task_id=None, origin=None, attention=False, proactive=False, visible_after=None, delivery=None):
    """One durable card per incident; an unchanged retry must not wake it again."""
    if kind not in get_args(Kind) or not 0 < len(title) <= 300 or len(body) > 2000 or (key is not None and not 0 < len(key) <= 256):
        raise ValueError('Ungültige Lumen-Mitteilung.')
    reference = Origin.model_validate(origin).model_dump(mode='json',exclude_none=True) if origin else {}
    from .notification_delivery import settings, schedule
    delivery=delivery or settings(db,{'id':user_id})
    row = db.execute('''INSERT INTO notifications(user_id,data_owner,title,body,kind,source_key,task_id,origin,attention,proactive,visible_after)
        VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
        ON CONFLICT(user_id,source_key) WHERE source_key IS NOT NULL DO UPDATE SET
        title=excluded.title,body=excluded.body,kind=excluded.kind,task_id=excluded.task_id,origin=excluded.origin,
        attention=excluded.attention,proactive=excluded.proactive,visible_after=excluded.visible_after,
        updated=clock_timestamp(),read=false,archived=false,resolved=false,snoozed_until=NULL
        WHERE ROW(notifications.title,notifications.body,notifications.kind,notifications.origin,notifications.attention,notifications.task_id,notifications.proactive)
        IS DISTINCT FROM ROW(excluded.title,excluded.body,excluded.kind,excluded.origin,excluded.attention,excluded.task_id,excluded.proactive)
        RETURNING id''', (user_id, storage, title, body, kind, key, task_id, Jsonb(reference), attention, proactive,
                          visible_after or datetime.now(timezone.utc))).fetchone()
    identity = row['id'] if row else db.execute('SELECT id FROM notifications WHERE user_id=%s AND source_key=%s', (user_id, key)).fetchone()['id']
    if row:
        schedule(db,user_id,identity,kind,visible_after or datetime.now(timezone.utc),delivery)
        event(db, storage, 'notification.created', {'id': identity})
    return identity


def proactive(db, task, evaluation, visible_after, summary=""):
    """Publish model-selected findings through the same inbox used by paired devices."""
    findings = evaluation.findings if evaluation is not None else []
    title = findings[0].title if len(findings) == 1 else task["title"]
    body = ("\n\n".join(item.title + "\n" + item.detail for item in findings) or summary)[:2000]
    identity = publish(db, task['actor_id'], task['data_owner'], title[:300], body,
                       kind='suggestion', key='routine:' + str(task['routine_id']) if task.get('routine_id') else None,
                       task_id=task['id'], attention=True, proactive=True, visible_after=visible_after)
    from .notification_delivery import settings
    delivery=settings(db,{'id':task['actor_id']})
    if 'suggestion' not in delivery.modes:
        db.execute("UPDATE notifications SET push_pending=coalesce((SELECT proactive_push FROM notification_preferences WHERE user_id=%s),false),push_after=visible_after,push_mode='immediate' WHERE id=%s AND NOT read AND NOT resolved AND NOT archived", (task['actor_id'], identity))
        configured=db.execute('SELECT delivery,proactive_push FROM notification_preferences WHERE user_id=%s',(task['actor_id'],)).fetchone()
        if configured and configured['delivery'] and configured['proactive_push']:
            from .notification_delivery import schedule
            schedule(db,task['actor_id'],identity,'suggestion',visible_after,delivery.model_copy(update={'modes':{**delivery.modes,'suggestion':'immediate'}}))
    return identity
