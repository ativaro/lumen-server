-- „Entsperren“: the administration lets a locked person in again. Additive: one more kind; the previous version
-- shows such an entry of its change log as „Konto gesperrt“.
ALTER TABLE people_history DROP CONSTRAINT people_history_kind_check,
 ADD CONSTRAINT people_history_kind_check CHECK (kind IN ('role','disable','invite','password_link','enable'));
