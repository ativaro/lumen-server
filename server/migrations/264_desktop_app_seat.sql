-- Whether an app session of a paired desktop was issued with the person's own key of that desktop
-- (`devices.seat_hash`, migration 263) as proof, not with the device token alone. Only such a session
-- counts as the person at the screen: the tasks it creates are watched (`task_create::mark`); a session issued
-- with the device token, which every program on the computer may hold, stays valid and works as before, but its
-- tasks are not watched. Written once, where the ticket is issued; a renewal never changes it. Existing sessions
-- and tickets read as issued without the key, the safe way round; no row is rewritten.
ALTER TABLE desktop_app_logins ADD COLUMN seated boolean NOT NULL DEFAULT false;
