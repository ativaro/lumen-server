-- A guest sees what is pinned in the chat, as far as they read the message itself; only members pin (`chat_pins`).
-- `lumen_guest_view` as before (461) with `pins`.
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
  -- What is pinned, the one pinned last first, as far as the guest reads the message itself: the same bounds as below.
  'pins', coalesce((SELECT jsonb_agg(jsonb_strip_nulls(jsonb_build_object(
      'id', m.id, 'from', coalesce(w.name, x.name, ''), 'lumen', CASE WHEN m.lumen THEN true END,
      'text', left(public.lumen_chat_words(m), 200), 'file', m.file->>'name')) ORDER BY p.created DESC, m.seq DESC)
    FROM public.chat_pins p
    JOIN public.chat_messages m ON m.id = p.message_id
    LEFT JOIN public.users w ON w.id = m.sender_id
    LEFT JOIN public.chat_guests x ON x.id = m.sender_id
    WHERE m.chat_id = g.chat_id AND m.seq > floor AND m.note IS NULL AND m.withdrawn IS NULL
      AND (m.body <> '' OR m.file IS NOT NULL)
      AND NOT EXISTS (SELECT 1 FROM public.chat_messages n WHERE n.id = m.reply_to AND n.note = 'meeting')), '[]'::jsonb),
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
