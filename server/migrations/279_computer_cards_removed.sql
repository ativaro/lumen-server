-- The narrow computer tools are gone (user decision of 07.12.2026, "Weg C"): the person's computer is reached by
-- `lumen_computer_*` while she lets Lumen use it; folder listing and reading in shared folders and the command
-- card have no successor. Nothing is rewritten or carried over: where a command was asked for (desktop_effects)
-- or a request of the old queue is kept (desktop_actions), this migration stops, names the tables and changes
-- nothing; whether such rows are dropped is the person's decision. Both tables are locked first, so that none
-- appears between the check and the drop. The release step before this one reads none of these objects and runs
-- on the result. An older release needs them again: because only empty ones are dropped, running the migrations
-- 273 and 274 once more and deleting this file's row in schema_migrations brings them back without loss.
LOCK TABLE desktop_actions, desktop_effects IN ACCESS EXCLUSIVE MODE;
DO $$
DECLARE effects bigint; actions bigint;
BEGIN
 SELECT count(*) INTO effects FROM desktop_effects;
 SELECT count(*) INTO actions FROM desktop_actions WHERE app IN ('computer','computer_effect');
 IF effects>0 OR actions>0 THEN
  RAISE EXCEPTION 'Migration 279 (alte Rechnerkarten weg) bricht ab, es gibt noch Einträge: desktop_effects: %, desktop_actions: %. Nichts wurde geändert. Sie entfallen ohne Datenübernahme; diese Zeilen zuerst klären.', effects, actions;
 END IF;
END $$;
DROP VIEW live_computer_actions;
ALTER TABLE desktop_actions
    DROP CONSTRAINT desktop_action_run_binding,
    DROP CONSTRAINT desktop_action_effect_binding,
    DROP CONSTRAINT desktop_action_payload,
    DROP CONSTRAINT desktop_action_result,
    DROP COLUMN effect_call,
    DROP COLUMN run_call,
    DROP COLUMN run_backend,
    DROP COLUMN run_backend_start,
    DROP COLUMN run_generation,
    DROP COLUMN run_request;
DROP TABLE desktop_effects;
-- The two checks as they were before the computer requests.
ALTER TABLE desktop_actions ADD CONSTRAINT desktop_action_payload CHECK (
 (file_id IS NOT NULL AND app IS NULL) OR
 (file_id IS NULL AND app IS NOT NULL AND app IN ('companion','system','system_snapshot','wake','management')));
ALTER TABLE desktop_actions ADD CONSTRAINT desktop_action_result CHECK (
 result IS NULL OR (app IN ('system_snapshot','management') AND state='completed' AND octet_length(result::text)<=8192)
);
