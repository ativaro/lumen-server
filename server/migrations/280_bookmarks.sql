-- Lumen Bookmarks: a person's tiles. `state`, `title` and `checked` are what the address said when it was
-- last asked, `note` is the one sentence on the tile and `noted` its time; `deleted` is the trash.
CREATE TABLE bookmarks (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    url text NOT NULL CHECK (octet_length(url) <= 2000),
    name text NOT NULL CHECK (char_length(name) <= 80),
    group_name text NOT NULL DEFAULT '' CHECK (char_length(group_name) <= 40),
    position integer NOT NULL DEFAULT 0 CHECK (position BETWEEN 0 AND 100000),
    note text NOT NULL DEFAULT '' CHECK (char_length(note) <= 300),
    noted timestamptz,
    state text NOT NULL DEFAULT 'unchecked' CHECK (state IN ('answers', 'silent', 'unchecked')),
    title text NOT NULL DEFAULT '',
    checked timestamptz,
    deleted timestamptz,
    created timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX bookmarks_user ON bookmarks (user_id);

ALTER TABLE bookmarks ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_bookmarks ON bookmarks USING (user_id = lumen_uid()) WITH CHECK (user_id = lumen_uid());
GRANT SELECT, INSERT, UPDATE, DELETE ON bookmarks TO lumen_app;
