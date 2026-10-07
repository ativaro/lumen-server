-- Batch identity reuses the existing per-device action lifecycle and expiry.
ALTER TABLE desktop_actions ADD COLUMN batch_id uuid;
CREATE UNIQUE INDEX desktop_actions_batch_target
 ON desktop_actions(user_id,batch_id,device_id) WHERE batch_id IS NOT NULL;
ALTER TABLE desktop_actions ADD CONSTRAINT desktop_diagnostic_batch
 CHECK(batch_id IS NULL OR (app IS NOT NULL AND app='system_snapshot'));
