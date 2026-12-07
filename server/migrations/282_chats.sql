-- Lumen Chat & Meet: people on this server write each other, one to one or in a group. Membership decides what a
-- person sees: whoever joins reads what is written from then on (`since`), whoever is removed loses the row and
-- with it everything. Only new tables.
CREATE TABLE chats (
    id uuid PRIMARY KEY,
    kind text NOT NULL CHECK (kind IN ('direct', 'group')),
    name text NOT NULL DEFAULT '' CHECK (char_length(name) <= 60),
    icon text NOT NULL DEFAULT '' CHECK (icon IN ('', 'house', 'mountain', 'leaf', 'ball')),
    -- The two accounts of a direct chat, the smaller id first: one chat per pair.
    pair text UNIQUE,
    created_by uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK ((kind = 'direct') = (pair IS NOT NULL)),
    CHECK ((kind = 'group') = (name <> '' AND icon <> ''))
);

CREATE TABLE chat_members (
    chat_id uuid NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    admin boolean NOT NULL DEFAULT false,
    -- Reads messages with a greater `seq`, and has read up to `read`.
    since bigint NOT NULL DEFAULT 0,
    read bigint NOT NULL DEFAULT 0,
    joined timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (chat_id, user_id)
);
CREATE INDEX chat_members_user ON chat_members (user_id);

-- A text, or with `note` what happened to a group (`about` is the person concerned, `body` a new name).
CREATE TABLE chat_messages (
    seq bigint GENERATED ALWAYS AS IDENTITY UNIQUE,
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    chat_id uuid NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    sender_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    body text NOT NULL DEFAULT '' CHECK (char_length(body) <= 8000),
    note text CHECK (note IN ('created', 'added', 'removed', 'left', 'renamed', 'pictured', 'admin')),
    about uuid REFERENCES users(id) ON DELETE CASCADE,
    reply_to uuid REFERENCES chat_messages(id) ON DELETE SET NULL,
    -- The sender's key for one message: sending it again stores nothing twice.
    client_key uuid,
    created timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (chat_id, sender_id, client_key),
    CHECK (note IS NOT NULL OR body <> '')
);
CREATE INDEX chat_messages_chat ON chat_messages (chat_id, seq);

-- What the caller is in a chat. These read the membership past row security; they say nothing about others.
CREATE FUNCTION lumen_chat_since(chat uuid) RETURNS bigint
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
 SELECT m.since FROM public.chat_members m JOIN public.users u ON u.id = m.user_id AND u.active
 WHERE m.chat_id = chat AND m.user_id = public.lumen_uid()
$$;
CREATE FUNCTION lumen_chat_admin(chat uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
 SELECT EXISTS (SELECT 1 FROM public.chat_members m JOIN public.users u ON u.id = m.user_id AND u.active
  WHERE m.chat_id = chat AND m.user_id = public.lumen_uid() AND m.admin)
$$;
-- The one moment before a new chat has members: its maker may then enter it.
CREATE FUNCTION lumen_chat_new(chat uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
 SELECT EXISTS (SELECT 1 FROM public.chats c WHERE c.id = chat AND c.created_by = public.lumen_uid()
  AND NOT EXISTS (SELECT 1 FROM public.chat_members m WHERE m.chat_id = c.id))
$$;
REVOKE ALL ON FUNCTION lumen_chat_since(uuid), lumen_chat_admin(uuid), lumen_chat_new(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_chat_since(uuid), lumen_chat_admin(uuid), lumen_chat_new(uuid) TO lumen_app;

ALTER TABLE chats ENABLE ROW LEVEL SECURITY;
CREATE POLICY chats_read ON chats FOR SELECT USING (lumen_chat_since(id) IS NOT NULL);
CREATE POLICY chats_create ON chats FOR INSERT WITH CHECK (created_by = lumen_uid());
CREATE POLICY chats_change ON chats FOR UPDATE USING (lumen_chat_admin(id));

ALTER TABLE chat_members ENABLE ROW LEVEL SECURITY;
CREATE POLICY chat_members_read ON chat_members FOR SELECT USING (lumen_chat_since(chat_id) IS NOT NULL);
CREATE POLICY chat_members_add ON chat_members FOR INSERT
    WITH CHECK (lumen_chat_admin(chat_id) OR (user_id = lumen_uid() AND lumen_chat_new(chat_id)));
CREATE POLICY chat_members_change ON chat_members FOR UPDATE
    USING (lumen_chat_admin(chat_id) OR (user_id = lumen_uid() AND lumen_chat_since(chat_id) IS NOT NULL));
CREATE POLICY chat_members_remove ON chat_members FOR DELETE USING (user_id = lumen_uid() OR lumen_chat_admin(chat_id));

ALTER TABLE chat_messages ENABLE ROW LEVEL SECURITY;
CREATE POLICY chat_messages_read ON chat_messages FOR SELECT USING (seq > lumen_chat_since(chat_id));
CREATE POLICY chat_messages_write ON chat_messages FOR INSERT
    WITH CHECK (sender_id = lumen_uid() AND lumen_chat_since(chat_id) IS NOT NULL);

-- Only these columns ever change: nobody's view of the history (`since`) or a chat's kind can be rewritten.
GRANT SELECT, INSERT, UPDATE (name, icon) ON chats TO lumen_app;
GRANT SELECT, INSERT, UPDATE (admin, read), DELETE ON chat_members TO lumen_app;
GRANT SELECT, INSERT ON chat_messages TO lumen_app;
