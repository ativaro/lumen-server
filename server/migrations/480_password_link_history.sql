-- A password link made by the administration stays in the change history: who made it, for whom and when.
-- The person reads it in her sign-in protocol. Additive: one more kind.
ALTER TABLE people_history DROP CONSTRAINT people_history_kind_check,
 ADD CONSTRAINT people_history_kind_check CHECK (kind IN ('role','disable','invite','password_link'));
