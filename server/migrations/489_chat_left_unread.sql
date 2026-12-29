-- „Als ungelesen markieren“: a person's own flag on a chat beside her read mark, which only goes forward. With nothing
-- new there the chat counts as one in her list and at „Chat & Meet“. No tick, event of another or Mitteilung reads it.
ALTER TABLE chat_members ADD COLUMN left_unread boolean NOT NULL DEFAULT false;
GRANT UPDATE (left_unread) ON chat_members TO lumen_app;
