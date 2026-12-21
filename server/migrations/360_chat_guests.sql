-- Lumen Chat & Meet: a guest in a group chat, without an account. A guest reads what is written from the day of the
-- invitation on and writes text; nothing else of Lumen. Their requests run as the role lumen_guest, which has no
-- right on any table and may only call the three functions lumen_guest_view, _send and _file below. Each of them
-- asks first whether the guest still is one (lumen_guest_now); lumen_uid() grants nothing there. Only additions, and
-- one rule of chat_messages changes (who a sender may be); no stored row changes.
DO $$ BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='lumen_guest') THEN CREATE ROLE lumen_guest NOLOGIN NOSUPERUSER NOBYPASSRLS; END IF; END $$;

CREATE TABLE chat_guests (
    id uuid PRIMARY KEY,
    chat_id uuid NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    invited_by uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name text NOT NULL CHECK (char_length(name) BETWEEN 1 AND 60),
    -- Reads messages with a greater `seq`, like a member.
    since bigint NOT NULL,
    -- The number of the link that counts. The link itself is not stored: the server derives it.
    link integer NOT NULL DEFAULT 1,
    created timestamptz NOT NULL DEFAULT clock_timestamp(),
    seen timestamptz,
    revoked timestamptz
);
CREATE INDEX chat_guests_chat ON chat_guests (chat_id);

ALTER TABLE chat_guests ENABLE ROW LEVEL SECURITY;
CREATE POLICY chat_guests_read ON chat_guests FOR SELECT USING (lumen_chat_since(chat_id) IS NOT NULL);
-- Only who manages a group invites, in their own name, and never further back than they can read themselves.
CREATE POLICY chat_guests_add ON chat_guests FOR INSERT WITH CHECK (invited_by = lumen_uid()
    AND lumen_chat_admin(chat_id) AND since >= lumen_chat_since(chat_id)
    AND EXISTS (SELECT 1 FROM chats c WHERE c.id = chat_id AND c.kind = 'group'));
CREATE POLICY chat_guests_change ON chat_guests FOR UPDATE USING (lumen_chat_admin(chat_id));
GRANT SELECT, INSERT, UPDATE (revoked) ON chat_guests TO lumen_app;

-- A guest is not a member by name either.
CREATE FUNCTION lumen_chat_guest_name() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, pg_temp AS $$
BEGIN
 IF EXISTS (SELECT 1 FROM public.chat_members m JOIN public.users u ON u.id = m.user_id
   WHERE m.chat_id = NEW.chat_id AND lower(u.name) = lower(NEW.name)) THEN
  RAISE EXCEPTION 'guest name of a member' USING ERRCODE = 'LG409';
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER chat_guest_name BEFORE INSERT ON chat_guests FOR EACH ROW EXECUTE FUNCTION lumen_chat_guest_name();

-- Who invited leaves the chat or is taken out: their guests end with them, and stay ended if they come back.
CREATE FUNCTION lumen_chat_guests_leave() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, pg_temp AS $$
BEGIN
 UPDATE public.chat_guests SET revoked = clock_timestamp()
  WHERE chat_id = OLD.chat_id AND invited_by = OLD.user_id AND revoked IS NULL;
 RETURN NULL;
END $$;
CREATE TRIGGER chat_guests_leave AFTER DELETE ON chat_members FOR EACH ROW EXECUTE FUNCTION lumen_chat_guests_leave();

-- A guest's message has their id as its sender, so every rule that asks "somebody else's words?" answers yes. The
-- reference to accounts goes; deleting an account still takes its messages with it.
ALTER TABLE chat_messages DROP CONSTRAINT chat_messages_sender_id_fkey;
CREATE FUNCTION lumen_chat_sender_gone() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, pg_temp AS $$
BEGIN
 DELETE FROM public.chat_messages WHERE sender_id = OLD.id;
 RETURN NULL;
END $$;
CREATE TRIGGER chat_sender_gone AFTER DELETE ON users FOR EACH ROW EXECUTE FUNCTION lumen_chat_sender_gone();

-- The notes of a guest coming and going, beside 'meeting' of migration 350 (transcripts).
ALTER TABLE chat_messages DROP CONSTRAINT chat_messages_note_check;
ALTER TABLE chat_messages ADD CONSTRAINT chat_messages_note_check
    CHECK (note IN ('created', 'added', 'removed', 'left', 'renamed', 'pictured', 'admin', 'meeting', 'guest', 'guest_left'));

-- The one rule who is a guest right now: not taken back, used within 30 days, of a group, and who invited is still an
-- active member of it. `number` is that of the link; NULL asks without a link.
CREATE FUNCTION lumen_guest_now(guest uuid, number integer) RETURNS public.chat_guests
LANGUAGE sql STABLE SET search_path = pg_catalog, pg_temp AS $$
 SELECT g.* FROM public.chat_guests g
 JOIN public.chats c ON c.id = g.chat_id AND c.kind = 'group'
 JOIN public.chat_members m ON m.chat_id = g.chat_id AND m.user_id = g.invited_by
 JOIN public.users u ON u.id = g.invited_by AND u.active
 WHERE g.id = guest AND (number IS NULL OR g.link = number) AND g.revoked IS NULL
  AND coalesce(g.seen, g.created) > clock_timestamp() - interval '30 days'
$$;

-- What a guest sees, and also what „Das sieht sie“ shows before and after the invitation: a list of exactly these
-- things. Only texts and files of the messages from `since` on, never one taken back, never a note of the group, the
-- minutes of a meeting (the answer to its note), a line of a transcript, a reference, pin, reaction or account id; a
-- quote only when its original is inside. `script`: whether what is said in the running meeting is written down.
-- `visit` counts as a use.
CREATE FUNCTION lumen_guest_view(guest uuid, number integer, visit boolean) RETURNS jsonb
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
      'quote', CASE WHEN q.id IS NOT NULL THEN jsonb_build_object('from', coalesce(qw.name, qx.name, ''),
        'text', left(q.body, 200), 'file', q.file->>'name') END)) AS line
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

-- A guest writes text. Sending the same `key` again stores nothing twice; 20 messages a minute at most. The open pages
-- of the members read again, and routines and wakes that watch this chat are told, as in `watchers`
-- (access/share.rs): without an account no named sender is met. The Mitteilungen are the server's next step (access/guests.rs). A guest starts no run.
CREATE FUNCTION lumen_guest_send(guest uuid, number integer, written text, key uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE g public.chat_guests; message uuid; at bigint;
BEGIN
 SELECT * INTO g FROM public.lumen_guest_now(guest, number);
 IF g.id IS NULL THEN RETURN NULL; END IF;
 -- Before the lock: a flood never queues for the chat, where the members write too. Asked once more under it.
 IF NOT EXISTS (SELECT 1 FROM public.chat_messages WHERE chat_id = g.chat_id AND sender_id = g.id AND client_key = key)
   AND (SELECT count(*) FROM public.chat_messages WHERE chat_id = g.chat_id AND sender_id = g.id
     AND created > clock_timestamp() - interval '1 minute') >= 20 THEN
  RAISE EXCEPTION 'guest flood' USING ERRCODE = 'LG429';
 END IF;
 -- The lock of every write to this chat (`chat::lock`); whether they still are a guest counts under it.
 PERFORM pg_advisory_xact_lock(hashtextextended('lumen-chat:' || g.chat_id, 0));
 SELECT * INTO g FROM public.lumen_guest_now(guest, number);
 IF g.id IS NULL THEN RETURN NULL; END IF;
 IF char_length(written) NOT BETWEEN 1 AND 8000 THEN RAISE EXCEPTION 'guest text' USING ERRCODE = '22023'; END IF;
 IF EXISTS (SELECT 1 FROM public.chat_messages WHERE chat_id = g.chat_id AND sender_id = g.id AND client_key = key) THEN
  RETURN jsonb_build_object('chat', g.chat_id);
 END IF;
 IF (SELECT count(*) FROM public.chat_messages WHERE chat_id = g.chat_id AND sender_id = g.id
   AND created > clock_timestamp() - interval '1 minute') >= 20 THEN
  RAISE EXCEPTION 'guest flood' USING ERRCODE = 'LG429';
 END IF;
 INSERT INTO public.chat_messages(chat_id, sender_id, body, client_key) VALUES (g.chat_id, g.id, written, key)
  RETURNING id, seq INTO message, at;
 UPDATE public.chat_guests SET seen = clock_timestamp() WHERE id = g.id;
 INSERT INTO public.events(data_owner, kind, payload)
  SELECT ROW(m.user_id, NULL)::public.lumen_data_owner, 'chat.changed', jsonb_build_object('id', g.chat_id)
  FROM public.chat_members m WHERE m.chat_id = g.chat_id;
 INSERT INTO public.events(data_owner, kind, payload)
  SELECT ROW(r.user_id, NULL)::public.lumen_data_owner, 'chat.message',
   jsonb_build_object('id', g.chat_id, 'seq', at, 'routine', r.id)
  FROM public.routines r
  JOIN public.chat_members m ON m.chat_id = r.chat_id AND m.user_id = r.user_id AND m.since < at
  JOIN public.users u ON u.id = r.user_id AND u.active
  WHERE r.chat_id = g.chat_id AND r.trigger = 'chat.message' AND r.enabled AND r.ended IS NULL
   AND cardinality(r.senders) = 0
   AND (cardinality(r.words) = 0 OR EXISTS (SELECT 1 FROM unnest(r.words) piece WHERE strpos(lower(written), lower(piece)) > 0));
 RETURN jsonb_build_object('chat', g.chat_id, 'new', jsonb_build_object('message', message, 'seq', at, 'by', g.invited_by, 'guest', g.id));
END $$;

-- The file of one message the guest sees, as it lies in the sender's own Drive, and where its bytes are.
CREATE FUNCTION lumen_guest_file(guest uuid, number integer, message uuid)
RETURNS TABLE (name text, size bigint, target text, key text, kind text, checked boolean, config text, header bytea)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
 SELECT f.name, f.size, t.id, coalesce(f.storage_key, f.id::text), t.kind, t.checked_at IS NOT NULL, t.config_cipher, o.header
 FROM public.lumen_guest_now(guest, number) g
 JOIN public.chat_messages m ON m.chat_id = g.chat_id AND m.seq > g.since AND m.note IS NULL AND m.withdrawn IS NULL
  AND NOT EXISTS (SELECT 1 FROM public.chat_messages n WHERE n.id = m.reply_to AND n.note = 'meeting')
 JOIN public.files f ON f.id = (m.file->>'id')::uuid AND f.data_owner = ROW(m.sender_id, NULL)::public.lumen_data_owner
  AND f.purpose = 'user' AND NOT f.trashed
 JOIN public.storage_targets t ON t.id = f.storage_target
 LEFT JOIN public.storage_objects o ON o.target_id = t.id AND o.key = coalesce(f.storage_key, f.id::text)
 WHERE m.id = message
$$;

-- lumen_guest may run exactly these. Every earlier function that runs with the owner's rights and was open to all
-- (PUBLIC) is from now on the app's alone.
REVOKE ALL ON FUNCTION lumen_chat_guest_name(), lumen_chat_guests_leave(), lumen_chat_sender_gone(),
    lumen_guest_now(uuid, integer), lumen_guest_view(uuid, integer, boolean), lumen_guest_send(uuid, integer, text, uuid),
    lumen_guest_file(uuid, integer, uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_guest_view(uuid, integer, boolean), lumen_guest_send(uuid, integer, text, uuid),
    lumen_guest_file(uuid, integer, uuid) TO lumen_guest;
DO $$ DECLARE f regprocedure; BEGIN
 FOR f IN SELECT p.oid::regprocedure FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
   WHERE n.nspname = 'public' AND p.prosecdef AND p.prorettype <> 'pg_catalog.trigger'::regtype
    AND EXISTS (SELECT 1 FROM aclexplode(coalesce(p.proacl, acldefault('f', p.proowner))) a
      WHERE a.grantee = 0 AND a.privilege_type = 'EXECUTE')
 LOOP
  EXECUTE format('REVOKE ALL ON FUNCTION %s FROM PUBLIC', f);
  EXECUTE format('GRANT EXECUTE ON FUNCTION %s TO lumen_app', f);
 END LOOP;
END $$;
