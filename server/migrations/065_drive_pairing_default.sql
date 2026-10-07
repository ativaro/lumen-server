-- Drive is available through an existing Desktop pairing. This one-time upgrade
-- does not enroll local folders; later explicit permission changes still win.
UPDATE devices SET capabilities=array_append(capabilities,'drive'),
 permissions_revision=permissions_revision+1
WHERE NOT revoked AND 'desktop'=ANY(capabilities) AND NOT ('drive'=ANY(capabilities));
UPDATE device_pairings SET capabilities=array_append(capabilities,'drive')
WHERE state='pending' AND expires>now() AND 'desktop'=ANY(capabilities)
 AND NOT ('drive'=ANY(capabilities));
