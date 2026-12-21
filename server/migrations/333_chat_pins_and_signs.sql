-- A chat a person keeps on top of her list, on every device of hers, and more reactions. No stored row changes.
ALTER TABLE chat_members ADD COLUMN pinned boolean NOT NULL DEFAULT false;
GRANT UPDATE (pinned) ON chat_members TO lumen_app;
ALTER TABLE chat_reactions DROP CONSTRAINT chat_reactions_sign_check;
ALTER TABLE chat_reactions ADD CONSTRAINT chat_reactions_sign_check
    CHECK (sign IN ('👍', '❤️', '😄', '🙏', '😂', '🎉', '👏', '👀', '✅', '🔥', '😮', '😢', '🤔', '💪', '🚚', '📦', '☕'));
