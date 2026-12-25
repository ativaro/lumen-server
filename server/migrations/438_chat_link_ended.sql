-- Whether the sender ended what they had let be read (`chat_links.readable`), so that the message and „Geteiltes“ tell
-- that apart from a reference that was never let be read. Only an addition: what was ended before this looks as before.
ALTER TABLE chat_links ADD COLUMN ended boolean NOT NULL DEFAULT false;
GRANT UPDATE (ended) ON chat_links TO lumen_app;
