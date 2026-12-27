-- Lumen Chat & Meet: the text of a voice message, written by this server's speech recognizer (`chat_said.rs`).
-- No row is rewritten: new columns, indexes, functions and triggers, and two functions replaced so that the words are
-- found and quoted. The message row is also the line of what waits: nothing is kept beside it.
--   said        the words; '' = nothing was recognized
--   said_due    set while the message waits to be written
--   said_tries  how often it was begun; begun, not waiting and without words = it failed
ALTER TABLE chat_messages ADD COLUMN said text;
ALTER TABLE chat_messages ADD COLUMN said_due timestamptz;
ALTER TABLE chat_messages ADD COLUMN said_tries smallint NOT NULL DEFAULT 0;
CREATE INDEX chat_messages_said_due ON chat_messages (said_due) WHERE said_due IS NOT NULL;
CREATE INDEX chat_messages_recording ON chat_messages ((file->>'id')) WHERE voice IS NOT NULL;

-- What somebody who reads the message gets of its text, and the one place that says when: only while its recording can
-- still be heard (the file of the sender's Drive, not in the bin, as `chat::attachment` and `lumen_guest_file` find
-- it). NULL once it cannot; else {"text"}, {"waiting"}, {"failed"}, or {} when it was never asked for. Who may read the
-- message is not asked here: row security of chat_messages and the guest's view do that.
CREATE FUNCTION lumen_chat_said(m chat_messages) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
 SELECT CASE WHEN m.said IS NOT NULL THEN jsonb_build_object('text', m.said)
   WHEN m.said_due IS NOT NULL THEN jsonb_build_object('waiting', true)
   WHEN m.said_tries > 0 THEN jsonb_build_object('failed', true) ELSE '{}'::jsonb END
 WHERE m.voice IS NOT NULL AND EXISTS (SELECT 1 FROM public.files f WHERE f.id = (m.file->>'id')::uuid
   AND f.data_owner = ROW(m.sender_id, NULL)::public.lumen_data_owner AND f.purpose = 'user' AND NOT f.trashed)
$$;
REVOKE ALL ON FUNCTION lumen_chat_said(chat_messages) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_chat_said(chat_messages) TO lumen_app;

-- What a message says to who reads it: written, and what is heard in its recording where that can be read. Search,
-- previews and Lumen read messages through it. Without rights and settings of its own, so that it is inlined and only a
-- recording asks `lumen_chat_said`.
CREATE FUNCTION lumen_chat_words(m chat_messages) RETURNS text
LANGUAGE sql STABLE AS $$
 SELECT CASE WHEN m.voice IS NULL THEN m.body
   ELSE concat_ws(E'\n', nullif(m.body, ''), nullif(public.lumen_chat_said(m) ->> 'text', '')) END
$$;
REVOKE ALL ON FUNCTION lumen_chat_words(chat_messages) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_chat_words(chat_messages) TO lumen_app;

-- The search finds what was said: `lumen_chat_find` (294) with the words of a recording beside the file name. Only a
-- recording that holds the words looked for is asked whether they can still be read.
CREATE OR REPLACE FUNCTION lumen_chat_find(words text[], person uuid, after_time timestamptz, before_time timestamptz,
    attached boolean, room uuid, below bigint, most int)
RETURNS SETOF bigint
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
 SELECT x.seq FROM public.chat_members m
 JOIN public.users u ON u.id = m.user_id AND u.active
 JOIN public.chat_messages x ON x.chat_id = m.chat_id AND x.seq > m.since
 WHERE m.user_id = public.lumen_uid() AND (room IS NULL OR m.chat_id = room)
   AND x.note IS NULL AND x.withdrawn IS NULL
   AND (below IS NULL OR x.seq < below)
   AND (person IS NULL OR x.sender_id = person)
   AND (after_time IS NULL OR x.created >= after_time)
   AND (before_time IS NULL OR x.created < before_time)
   AND (NOT attached OR x.file IS NOT NULL OR x.links > 0)
   AND (concat_ws(E'\n', x.body, x.file ->> 'name') ILIKE ALL (words)
     OR x.said <> '' AND concat_ws(E'\n', x.said, x.file ->> 'name') ILIKE ALL (words)
       AND public.lumen_chat_said(x) ->> 'text' IS NOT NULL)
 ORDER BY x.seq DESC LIMIT most
$$;

-- Taken back: nothing of what was said stays, also when the version before this one takes it back.
CREATE FUNCTION lumen_chat_said_withdrawn() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN NEW.said := NULL; NEW.said_due := NULL; NEW.said_tries := 0; RETURN NEW; END $$;
CREATE TRIGGER chat_messages_said_withdrawn BEFORE UPDATE ON chat_messages FOR EACH ROW
    WHEN (NEW.withdrawn IS NOT NULL) EXECUTE FUNCTION lumen_chat_said_withdrawn();

-- A recording deleted for good takes its text with it.
CREATE FUNCTION lumen_chat_said_unrecorded() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
 UPDATE public.chat_messages SET said = NULL, said_due = NULL, said_tries = 0
  WHERE voice IS NOT NULL AND file->>'id' = OLD.id::text;
 RETURN NULL;
END $$;
CREATE TRIGGER files_chat_said AFTER DELETE ON files FOR EACH ROW EXECUTE FUNCTION lumen_chat_said_unrecorded();

-- A guest hears a voice message, so a guest reads it: `lumen_guest_view` (360) with `said` added, and a quote of a
-- voice message with its words.
CREATE OR REPLACE FUNCTION lumen_guest_view(guest uuid, number integer, visit boolean) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE g public.chat_guests; floor bigint; running uuid; written_down boolean;
BEGIN
 SELECT * INTO g FROM public.lumen_guest_now(guest, number);
 IF g.id IS NULL THEN RETURN NULL; END IF;
 -- A member who looks through it (the preview and „Das sieht sie“: lumen.user_id is set there, never for a guest) sees
 -- no further back than they read themselves (`chat_messages_read`, 282). For the guest the second value is NULL.
 floor := greatest(g.since, public.lumen_chat_since(g.chat_id));
 IF visit AND (g.seen IS NULL OR g.seen < clock_timestamp() - interval '1 hour') THEN
  UPDATE public.chat_guests SET seen = clock_timestamp() WHERE id = g.id;
 END IF;
 -- The meeting that is on: begun at once, or set for a time that has come.
 SELECT m.id, m.script INTO running, written_down FROM public.chat_meetings m WHERE m.chat_id = g.chat_id
  AND m.ended IS NULL AND coalesce(m.starts, m.created) > clock_timestamp() - interval '1 day'
  AND coalesce(m.starts, m.created) <= clock_timestamp() ORDER BY m.created DESC, m.id LIMIT 1;
 RETURN jsonb_build_object(
  'name', (SELECT c.name FROM public.chats c WHERE c.id = g.chat_id),
  'by', (SELECT u.name FROM public.users u WHERE u.id = g.invited_by),
  'you', g.name,
  'meeting', running,
  'script', coalesce(written_down, false),
  -- the latest 200 messages; older pages once a guest stays for long.
  'messages', coalesce((SELECT jsonb_agg(t.line ORDER BY t.seq) FROM (
    SELECT m.seq, jsonb_strip_nulls(jsonb_build_object(
      'id', m.id, 'seq', m.seq, 'from', coalesce(w.name, x.name, ''), 'guest', CASE WHEN x.id IS NOT NULL THEN true END,
      'own', CASE WHEN m.sender_id = g.id THEN true END, 'lumen', CASE WHEN m.lumen THEN true END, 'text', m.body,
      'created', m.created, 'edited', CASE WHEN m.edited IS NOT NULL THEN true END,
      'forwarded', CASE WHEN m.forwarded IS NOT NULL THEN true END,
      'file', CASE WHEN m.file IS NOT NULL THEN jsonb_build_object('name', m.file->>'name', 'size', m.file->'size') END,
      'voice', m.voice,
      'said', CASE WHEN m.voice IS NOT NULL THEN public.lumen_chat_said(m)->>'text' END,
      'quote', CASE WHEN q.id IS NOT NULL THEN jsonb_build_object('from', coalesce(qw.name, qx.name, ''),
        'text', left(public.lumen_chat_words(q), 200), 'file', q.file->>'name') END)) AS line
    FROM public.chat_messages m
    LEFT JOIN public.users w ON w.id = m.sender_id
    LEFT JOIN public.chat_guests x ON x.id = m.sender_id
    LEFT JOIN public.chat_messages q ON q.id = m.reply_to AND q.chat_id = m.chat_id AND q.seq > floor
      AND q.note IS NULL AND q.withdrawn IS NULL
      AND NOT EXISTS (SELECT 1 FROM public.chat_messages n WHERE n.id = q.reply_to AND n.note = 'meeting')
    LEFT JOIN public.users qw ON qw.id = q.sender_id
    LEFT JOIN public.chat_guests qx ON qx.id = q.sender_id
    WHERE m.chat_id = g.chat_id AND m.seq > floor AND m.note IS NULL AND m.withdrawn IS NULL
      AND (m.body <> '' OR m.file IS NOT NULL)
      AND NOT EXISTS (SELECT 1 FROM public.chat_messages n WHERE n.id = m.reply_to AND n.note = 'meeting')
    ORDER BY m.seq DESC LIMIT 200) t), '[]'::jsonb));
END $$;
