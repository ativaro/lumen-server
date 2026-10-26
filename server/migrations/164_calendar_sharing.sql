-- New Lumen calendars only; existing CalDAV accounts and appointments are untouched.
CREATE TABLE inbox_calendars (
 id uuid PRIMARY KEY,
 owner_id uuid NOT NULL REFERENCES users(id),
 title text NOT NULL CHECK(char_length(btrim(title)) BETWEEN 1 AND 100),
 revision integer NOT NULL DEFAULT 1,
 archived boolean NOT NULL DEFAULT false,
 created timestamptz NOT NULL DEFAULT now(),
 updated timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE inbox_calendar_members (
 id uuid PRIMARY KEY,
 calendar_id uuid NOT NULL REFERENCES inbox_calendars(id),
 recipient_id uuid NOT NULL REFERENCES users(id),
 role text NOT NULL CHECK(role IN ('reader','editor')),
 state text NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','accepted')),
 revision integer NOT NULL DEFAULT 1,
 created timestamptz NOT NULL DEFAULT now(),
 updated timestamptz NOT NULL DEFAULT now(),
 UNIQUE(calendar_id,recipient_id)
);
CREATE FUNCTION lumen_calendar_role(identity uuid) RETURNS text
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
 SELECT CASE WHEN c.owner_id=u.id THEN 'owner'
   WHEN m.state='accepted' THEN m.role WHEN m.state='pending' THEN 'invited' END
 FROM public.inbox_calendars c JOIN public.users u ON u.id=public.lumen_uid() AND u.active
 LEFT JOIN public.inbox_calendar_members m ON m.calendar_id=c.id AND m.recipient_id=u.id
 WHERE c.id=identity AND NOT c.archived
$$;
REVOKE ALL ON FUNCTION lumen_calendar_role(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_calendar_role(uuid) TO lumen_app;
ALTER TABLE inbox_calendars ENABLE ROW LEVEL SECURITY;
CREATE POLICY calendar_visible ON inbox_calendars FOR SELECT
 USING(owner_id=lumen_uid() OR lumen_calendar_role(id) IS NOT NULL);
CREATE POLICY calendar_create ON inbox_calendars FOR INSERT WITH CHECK(owner_id=lumen_uid());
CREATE POLICY calendar_update ON inbox_calendars FOR UPDATE
 USING(owner_id=lumen_uid()) WITH CHECK(owner_id=lumen_uid());
GRANT SELECT,INSERT ON inbox_calendars TO lumen_app;
GRANT UPDATE(title,archived,revision,updated) ON inbox_calendars TO lumen_app;

ALTER TABLE inbox_calendar_members ENABLE ROW LEVEL SECURITY;
CREATE POLICY calendar_members_visible ON inbox_calendar_members FOR SELECT
 USING(recipient_id=lumen_uid() OR lumen_calendar_role(calendar_id)='owner');
CREATE POLICY calendar_member_create ON inbox_calendar_members FOR INSERT
 WITH CHECK(lumen_calendar_role(calendar_id)='owner');
CREATE POLICY calendar_member_update ON inbox_calendar_members FOR UPDATE
 USING(lumen_calendar_role(calendar_id)='owner') WITH CHECK(lumen_calendar_role(calendar_id)='owner');
CREATE POLICY calendar_member_delete ON inbox_calendar_members FOR DELETE
 USING(lumen_calendar_role(calendar_id)='owner' OR recipient_id=lumen_uid());
GRANT SELECT,INSERT,DELETE ON inbox_calendar_members TO lumen_app;
GRANT UPDATE(role,revision,updated) ON inbox_calendar_members TO lumen_app;

-- Recipients may accept an exact invitation, never change its role or owner.
CREATE FUNCTION lumen_calendar_accept(identity uuid, invitation uuid) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
 UPDATE public.inbox_calendar_members SET state='accepted',revision=revision+1,updated=now()
 WHERE id=invitation AND calendar_id=identity AND recipient_id=public.lumen_uid()
   AND state='pending' AND public.lumen_calendar_role(identity)='invited';
 RETURN FOUND;
END $$;
REVOKE ALL ON FUNCTION lumen_calendar_accept(uuid,uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_calendar_accept(uuid,uuid) TO lumen_app;

CREATE TABLE inbox_calendar_events (
 id uuid PRIMARY KEY,
 calendar_id uuid NOT NULL REFERENCES inbox_calendars(id),
 creator_id uuid NOT NULL REFERENCES users(id),
 payload jsonb NOT NULL,
 starts_at timestamptz NOT NULL,
 ends_at timestamptz NOT NULL CHECK(ends_at>starts_at),
 revision integer NOT NULL DEFAULT 1,
 created timestamptz NOT NULL DEFAULT now(),
 updated timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE inbox_calendar_events ENABLE ROW LEVEL SECURITY;
CREATE POLICY calendar_events_visible ON inbox_calendar_events FOR SELECT
 USING(lumen_calendar_role(calendar_id) IN ('owner','editor','reader'));
CREATE POLICY calendar_events_create ON inbox_calendar_events FOR INSERT
 WITH CHECK(lumen_calendar_role(calendar_id) IN ('owner','editor') AND creator_id=lumen_uid());
CREATE POLICY calendar_events_update ON inbox_calendar_events FOR UPDATE
 USING(lumen_calendar_role(calendar_id) IN ('owner','editor'))
 WITH CHECK(lumen_calendar_role(calendar_id) IN ('owner','editor'));
CREATE POLICY calendar_events_delete ON inbox_calendar_events FOR DELETE
 USING(lumen_calendar_role(calendar_id) IN ('owner','editor'));
GRANT SELECT,INSERT,DELETE ON inbox_calendar_events TO lumen_app;
GRANT UPDATE(payload,starts_at,ends_at,revision,updated) ON inbox_calendar_events TO lumen_app;
CREATE INDEX inbox_calendar_event_range ON inbox_calendar_events(calendar_id,starts_at,id);
CREATE INDEX inbox_calendar_recipient ON inbox_calendar_members(recipient_id,calendar_id);
