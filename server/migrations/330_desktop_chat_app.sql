-- Lumen Chat as a window of the desktop: the eighth app a paired desktop opens with its own session. The device
-- right `chat` is the gate, checked like the right of every other app; chats stay readable to members only.
ALTER TABLE desktop_app_logins DROP CONSTRAINT desktop_app_logins_app_check;
ALTER TABLE desktop_app_logins ADD CHECK(app IN ('notes','projects','code','compose','audio','vault','inbox','photos','chat'));
