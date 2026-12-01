-- Why a task is not watched, where the reason is the desktop application: the person typed it in a session bound
-- to her paired desktop, but that session is not hers for the Server because it was issued without her own key of
-- the desktop (`devices.seat_hash`, migrations 263 and 264). Written once, where the task is created
-- (`task_create::mark`), so that the refusal of a changing tool, and the text a run is given, can say exactly that
-- and the way out (connect the desktop application once more). Existing tasks read as false; no row is rewritten.
ALTER TABLE tasks ADD COLUMN device_key_missing boolean NOT NULL DEFAULT false;
