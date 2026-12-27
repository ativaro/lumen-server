-- Who is brought back into a group reads again what she could read before she was removed. What was written in between
-- stays hidden from her, also where it changed an older message. Only removals from this version on are remembered: the
-- earlier ones left nothing to go by.

-- One row per time someone was in a chat and left it: she could read after `since` (as `chat_members.since`) up to
-- `until`, the newest number the chat had when she went, and was there from `joined` to `gone`. No role of the
-- application reads this table.
CREATE TABLE chat_past (
    chat_id uuid NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    since bigint NOT NULL,
    until bigint NOT NULL CHECK (until > since),
    joined timestamptz NOT NULL,
    gone timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX chat_past_member ON chat_past(chat_id, user_id);
ALTER TABLE chat_past ENABLE ROW LEVEL SECURITY;

CREATE FUNCTION lumen_chat_remember() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    -- An account or a chat that goes takes its places in chats along: then there is nothing to remember.
    IF EXISTS (SELECT 1 FROM public.users u WHERE u.id = OLD.user_id)
       AND EXISTS (SELECT 1 FROM public.chats c WHERE c.id = OLD.chat_id) THEN
        INSERT INTO public.chat_past(chat_id, user_id, since, until, joined)
        SELECT OLD.chat_id, OLD.user_id, OLD.since, n.until, OLD.joined FROM (SELECT greatest(
            coalesce((SELECT max(seq) FROM public.chat_messages WHERE chat_id = OLD.chat_id), 0),
            coalesce((SELECT max(seq) FROM public.meeting_lines WHERE chat_id = OLD.chat_id), 0)) AS until) n
        WHERE n.until > OLD.since;
    END IF;
    RETURN NULL;
END $$;
REVOKE ALL ON FUNCTION lumen_chat_remember() FROM PUBLIC;
CREATE TRIGGER chat_members_remember AFTER DELETE ON chat_members
    FOR EACH ROW EXECUTE FUNCTION lumen_chat_remember();

-- The one place that says what of a chat someone may read, as spans of its numbers: everything after she joined, and
-- what she could read before. Whoever is not in the chat reads nothing. The rules of the tables, the searches and the
-- lists of readers go by it. Only functions of the owner call it.
CREATE FUNCTION lumen_chat_spans(chat uuid, person uuid) RETURNS TABLE(after bigint, upto bigint)
LANGUAGE sql STABLE AS $$
    SELECT m.since, 9223372036854775807 FROM public.chat_members m
    JOIN public.users u ON u.id = m.user_id AND u.active
    WHERE m.chat_id = chat AND m.user_id = person
    UNION ALL
    SELECT p.since, p.until FROM public.chat_past p
    WHERE p.chat_id = chat AND p.user_id = person AND EXISTS (
        SELECT 1 FROM public.chat_members m JOIN public.users u ON u.id = m.user_id AND u.active
        WHERE m.chat_id = chat AND m.user_id = person)
$$;
REVOKE ALL ON FUNCTION lumen_chat_spans(uuid, uuid) FROM PUBLIC;

-- Was she in the chat when this was written? Asked of a message from before she was last added: a text an edit put
-- there while she was away is as hidden as a new message. The words from before are not kept, so it stays hidden whole.
CREATE FUNCTION lumen_chat_saw(chat uuid, person uuid, written timestamp with time zone) RETURNS boolean
LANGUAGE sql STABLE AS $$
    SELECT written IS NULL
        OR EXISTS (SELECT 1 FROM public.chat_members m
            WHERE m.chat_id = chat AND m.user_id = person AND written >= m.joined)
        OR EXISTS (SELECT 1 FROM public.chat_past p
            WHERE p.chat_id = chat AND p.user_id = person AND written >= p.joined AND written <= p.gone)
$$;
REVOKE ALL ON FUNCTION lumen_chat_saw(uuid, uuid, timestamp with time zone) FROM PUBLIC;

-- For the rows below where she joined (`lumen_chat_since`): could she read it before? The rules of the tables ask this
-- for every such row a query walks, so it is plpgsql (the plan is kept) and first looks at `chat_past` alone. `edited`
-- is when the row's text was last changed, or for something put on a message when that was: she has it only if she was
-- in the chat then.
CREATE FUNCTION lumen_chat_back(chat uuid, number bigint, edited timestamp with time zone) RETURNS boolean
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM public.chat_past p WHERE p.chat_id = chat AND p.user_id = public.lumen_uid()
        AND number > p.since AND number <= p.until) THEN
        RETURN false;
    END IF;
    RETURN public.lumen_chat_since(chat) IS NOT NULL
        AND (edited IS NULL OR public.lumen_chat_saw(chat, public.lumen_uid(), edited));
END $$;
-- The caller's spans of one chat, for a page of its history: bounded by them it does not walk what stays hidden.
CREATE FUNCTION lumen_chat_open(chat uuid) RETURNS TABLE(after bigint, upto bigint)
LANGUAGE sql STABLE SECURITY DEFINER ROWS 4 SET search_path = pg_catalog, pg_temp AS $$
    SELECT * FROM public.lumen_chat_spans(chat, public.lumen_uid())
$$;
-- Which members of a chat of the caller can read each of these numbers.
CREATE FUNCTION lumen_chat_readers(chat uuid, numbers bigint[]) RETURNS TABLE(person uuid, number bigint)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    SELECT m.user_id, n.number FROM public.chat_members m
    CROSS JOIN unnest(numbers) AS n(number)
    WHERE m.chat_id = chat AND public.lumen_chat_since(chat) IS NOT NULL AND EXISTS (
        SELECT 1 FROM public.lumen_chat_spans(chat, m.user_id) s WHERE n.number > s.after AND n.number <= s.upto)
        AND (n.number > m.since OR EXISTS (
            SELECT 1 FROM public.chat_messages x WHERE x.chat_id = chat AND x.seq = n.number
                AND public.lumen_chat_saw(chat, m.user_id, x.edited)))
$$;
-- What everybody who reads along can read, as one set of numbers: for what Lumen says in a chat, which all of them see.
-- Whoever joined last, guests too, bounds it, but for what they could read before; a text changed while one of them was
-- away is left out. Only for a member.
CREATE FUNCTION lumen_chat_common(chat uuid) RETURNS int8multirange
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    WITH seen AS (
        SELECT range_agg(int8range(s.after, s.upto, '(]')) AS part FROM (
            SELECT m.user_id, m.since AS after, NULL::bigint AS upto FROM public.chat_members m WHERE m.chat_id = chat
            UNION ALL
            SELECT p.user_id, p.since, p.until FROM public.chat_past p
            JOIN public.chat_members m ON m.chat_id = p.chat_id AND m.user_id = p.user_id WHERE p.chat_id = chat
        ) s GROUP BY s.user_id
        UNION ALL
        SELECT int8multirange(int8range(g.since, NULL, '(]')) FROM public.chat_guests g
        WHERE g.chat_id = chat AND g.revoked IS NULL
    ), changed AS (
        SELECT range_agg(int8range(x.seq, x.seq, '[]')) AS part FROM public.chat_past p
        JOIN public.chat_members m ON m.chat_id = p.chat_id AND m.user_id = p.user_id
        JOIN public.chat_messages x ON x.chat_id = p.chat_id AND x.seq > p.since AND x.seq <= p.until
            AND x.edited IS NOT NULL
        WHERE p.chat_id = chat AND NOT public.lumen_chat_saw(chat, m.user_id, x.edited)
    )
    SELECT CASE WHEN public.lumen_chat_since(chat) IS NULL THEN '{}'::int8multirange
        ELSE (SELECT range_intersect_agg(part) FROM seen) - coalesce((SELECT part FROM changed), '{}') END
$$;
CREATE INDEX chat_messages_edited ON chat_messages(chat_id, seq) WHERE edited IS NOT NULL;
-- Whether everybody in the chat was in it when something was put on message `number`: for what Lumen says there, which
-- all of them see. Yes where nobody reads along (`chat` is NULL) and where nothing was put later (`put` is NULL).
CREATE FUNCTION lumen_chat_all_saw(chat uuid, number bigint, put timestamp with time zone) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    SELECT chat IS NULL OR put IS NULL OR public.lumen_chat_since(chat) IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM public.chat_members m
        WHERE m.chat_id = chat AND number <= m.since AND NOT public.lumen_chat_saw(chat, m.user_id, put))
$$;
REVOKE ALL ON FUNCTION lumen_chat_back(uuid, bigint, timestamp with time zone), lumen_chat_open(uuid),
    lumen_chat_readers(uuid, bigint[]), lumen_chat_common(uuid),
    lumen_chat_all_saw(uuid, bigint, timestamp with time zone) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_chat_back(uuid, bigint, timestamp with time zone), lumen_chat_open(uuid),
    lumen_chat_readers(uuid, bigint[]), lumen_chat_common(uuid),
    lumen_chat_all_saw(uuid, bigint, timestamp with time zone) TO lumen_app;

-- When reading or writing was last granted after sending the message. NULL if neither was granted later.
-- As the trigger of 459, which also keeps this; so it holds for what an older server lets be read as well.
ALTER TABLE chat_links ADD COLUMN opened timestamptz;
CREATE OR REPLACE FUNCTION lumen_chat_link_write() RETURNS trigger LANGUAGE plpgsql SET search_path=public,pg_temp AS $$
BEGIN
 IF NOT NEW.readable THEN NEW.writable := false; END IF;
 IF (NEW.readable AND NOT OLD.readable) OR (NEW.writable AND NOT OLD.writable) THEN
    NEW.opened := clock_timestamp();
 END IF;
 RETURN NEW;
END $$;

-- What was put on an older message later (a reaction, a pin, a mark, a thing made from it) is hers only if she was in
-- the chat then. The time is named with its table: the message has a column of the same name.
ALTER POLICY chat_reactions_read ON chat_reactions
    USING (EXISTS (SELECT 1 FROM chat_messages m WHERE m.id = message_id AND (m.seq > lumen_chat_since(m.chat_id)
        OR lumen_chat_back(m.chat_id, m.seq, chat_reactions.created))));
ALTER POLICY chat_pins_read ON chat_pins
    USING (EXISTS (SELECT 1 FROM chat_messages m WHERE m.id = message_id AND (m.seq > lumen_chat_since(m.chat_id)
        OR lumen_chat_back(m.chat_id, m.seq, chat_pins.created))));
ALTER POLICY chat_marks_read ON chat_marks
    USING (EXISTS (SELECT 1 FROM chat_messages m WHERE m.id = message_id AND (m.seq > lumen_chat_since(m.chat_id)
        OR lumen_chat_back(m.chat_id, m.seq, chat_marks.created))));
ALTER POLICY chat_links_read ON chat_links
    USING (lumen_chat_since(chat_id) IS NOT NULL
        AND (message_id IS NULL OR EXISTS (SELECT 1 FROM chat_messages m WHERE m.id = message_id
            AND (chat_links.how <> 'made' OR m.seq > lumen_chat_since(m.chat_id)
                OR lumen_chat_back(m.chat_id, m.seq, chat_links.created)))));
-- A message carries one pin: one she does not see does not keep her from pinning it.
CREATE FUNCTION lumen_chat_pin_anew() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    DELETE FROM public.chat_pins p USING public.chat_messages m
    WHERE p.message_id = NEW.message_id AND m.id = p.message_id AND m.seq <= public.lumen_chat_since(m.chat_id)
        AND NOT public.lumen_chat_back(m.chat_id, m.seq, p.created);
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION lumen_chat_pin_anew() FROM PUBLIC;
CREATE TRIGGER chat_pins_anew BEFORE INSERT ON chat_pins FOR EACH ROW EXECUTE FUNCTION lumen_chat_pin_anew();

ALTER POLICY chat_messages_read ON chat_messages
    USING (seq > lumen_chat_since(chat_id) OR lumen_chat_back(chat_id, seq, edited));
-- Changing and taking back stay as they were (`chat_messages_change`, 288): not what came before she was added again.
ALTER POLICY meeting_lines_read ON meeting_lines
    USING (seq > lumen_chat_since(chat_id) OR lumen_chat_back(chat_id, seq, NULL));

-- The searches as before (462, 460), span by span: the bounds stay bounds of the index over one chat.
CREATE OR REPLACE FUNCTION lumen_chat_find(words text[], person uuid, after_time timestamp with time zone,
    before_time timestamp with time zone, attached boolean, room uuid, below bigint, most integer)
RETURNS SETOF bigint LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp
SET enable_sort = off SET enable_incremental_sort = off AS $$
 SELECT x.seq FROM public.chat_members m
 CROSS JOIN LATERAL public.lumen_chat_spans(m.chat_id, m.user_id) s
 CROSS JOIN LATERAL (
   SELECT c.seq FROM public.chat_messages c
   WHERE c.chat_id >= m.chat_id AND c.chat_id <= m.chat_id AND c.seq > s.after AND c.seq <= s.upto
     AND (c.edited IS NULL OR c.seq > m.since OR public.lumen_chat_saw(m.chat_id, m.user_id, c.edited))
     AND c.note IS NULL AND c.withdrawn IS NULL
     AND (below IS NULL OR c.seq < below)
     AND (person IS NULL OR c.sender_id = person)
     AND (after_time IS NULL OR c.created >= after_time)
     AND (before_time IS NULL OR c.created < before_time)
     AND (NOT attached OR c.file IS NOT NULL OR c.links > 0)
     AND (concat_ws(E'\n', c.body, c.file ->> 'name') ILIKE ALL (words)
       OR c.said <> '' AND concat_ws(E'\n', c.said, c.file ->> 'name') ILIKE ALL (words)
         AND public.lumen_chat_said(c) ->> 'text' IS NOT NULL)
   ORDER BY c.chat_id DESC, c.seq DESC LIMIT most) x
 WHERE m.user_id = public.lumen_uid() AND (room IS NULL OR m.chat_id = room)
 ORDER BY x.seq DESC LIMIT most
$$;

CREATE OR REPLACE FUNCTION lumen_chat_carrying(person uuid, after_time timestamp with time zone,
    before_time timestamp with time zone, room uuid, above bigint, below bigint, patterns text[], words text)
RETURNS SETOF bigint LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp
SET plan_cache_mode = force_custom_plan AS $$
 WITH carried AS MATERIALIZED (
   SELECT x.seq, x.links, CASE WHEN x.file -> 'read' = 'true' THEN (x.file ->> 'id')::uuid END AS file
   FROM public.chat_members m
   CROSS JOIN LATERAL public.lumen_chat_spans(m.chat_id, m.user_id) s
   JOIN public.chat_messages x ON x.chat_id = m.chat_id AND x.seq > s.after AND x.seq <= s.upto
   WHERE m.user_id = public.lumen_uid() AND (room IS NULL OR m.chat_id = room)
     AND x.note IS NULL AND x.withdrawn IS NULL AND (x.links > 0 OR x.file -> 'read' = 'true')
     AND x.seq > above AND (below IS NULL OR x.seq < below)
     AND (person IS NULL OR x.sender_id = person)
     AND (after_time IS NULL OR x.created >= after_time)
     AND (before_time IS NULL OR x.created < before_time)
 ), holding AS (
   SELECT f.id FROM public.files f WHERE f.id IN (SELECT file FROM carried WHERE links = 0) AND f.name ILIKE ALL (patterns)
   UNION
   SELECT s.file_id FROM public.document_sections s
   WHERE s.file_id IN (SELECT file FROM carried WHERE links = 0) AND s.search @@ plainto_tsquery('simple', words)
 )
 SELECT seq FROM carried WHERE links > 0 OR file IN (SELECT id FROM holding) ORDER BY seq DESC
$$;

CREATE OR REPLACE FUNCTION lumen_meeting_find(patterns text[], person uuid, after_time timestamp with time zone,
    before_time timestamp with time zone, room uuid, below bigint, most integer)
RETURNS SETOF bigint LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
 SELECT x.seq FROM public.chat_members m
 CROSS JOIN LATERAL public.lumen_chat_spans(m.chat_id, m.user_id) s
 CROSS JOIN LATERAL (
   SELECT l.seq FROM public.meeting_lines l
   WHERE l.chat_id = m.chat_id AND l.seq + 0 > s.after AND l.seq + 0 <= s.upto AND (below IS NULL OR l.seq + 0 < below)
     AND (person IS NULL OR l.user_id = person)
     AND (after_time IS NULL OR l.said >= after_time)
     AND (before_time IS NULL OR l.said < before_time)
     AND l.words ILIKE ALL (patterns) AND l.words <> '[Hier fehlt etwas]'
   ORDER BY l.seq + 0 DESC LIMIT most) x
 WHERE m.user_id = public.lumen_uid() AND (room IS NULL OR m.chat_id = room)
 ORDER BY x.seq DESC LIMIT most
$$;
