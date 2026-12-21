-- Chat reaches the devices that are paired already, without pairing again (user decision of 17.12.2026): every
-- active device that may talk to Lumen today (`tasks`, conversations and tasks) gets `chat`. A device paired
-- for less, say for photos alone, and a revoked one stay as they are; a later change of the rights wins.
-- Adding a right changes no other one, so no permission revision moves and nothing bound to one ends.
UPDATE devices SET capabilities=array_append(capabilities,'chat')
WHERE NOT revoked AND 'tasks'=ANY(capabilities) AND NOT 'chat'=ANY(capabilities);
-- A pairing under way would otherwise write the old rights back when it is approved.
UPDATE device_pairings SET capabilities=array_append(capabilities,'chat')
WHERE state='pending' AND expires>now() AND 'tasks'=ANY(capabilities) AND NOT 'chat'=ANY(capabilities);
