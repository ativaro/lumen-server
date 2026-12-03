-- Person-only device decisions. The task owns the private output through its tool call.
-- No existing action or result is rewritten. Old servers cannot enqueue this new kind.
CREATE TABLE desktop_effects (
    call_id uuid PRIMARY KEY REFERENCES assistant_tool_calls(id) ON DELETE CASCADE,
    device_id uuid NOT NULL REFERENCES devices(id),
    selection jsonb NOT NULL,
    snapshot jsonb NOT NULL,
    decided_by uuid REFERENCES users(id),
    private_result jsonb CHECK (private_result IS NULL OR decided_by IS NOT NULL)
);
-- No table grant to lumen_app. Only the checked person/device routes may use it.
REVOKE ALL ON desktop_effects FROM PUBLIC, lumen_app;
ALTER TABLE desktop_actions ADD COLUMN effect_call uuid
    REFERENCES desktop_effects(call_id) ON DELETE CASCADE;
CREATE UNIQUE INDEX desktop_effect_action ON desktop_actions(effect_call) WHERE effect_call IS NOT NULL;
ALTER TABLE desktop_actions ADD CONSTRAINT desktop_action_effect_binding
    CHECK ((app IS NOT DISTINCT FROM 'computer_effect') = (effect_call IS NOT NULL)) NOT VALID;
ALTER TABLE desktop_actions DROP CONSTRAINT desktop_action_payload;
ALTER TABLE desktop_actions ADD CONSTRAINT desktop_action_payload CHECK (
 (file_id IS NOT NULL AND app IS NULL) OR
 (file_id IS NULL AND app IS NOT NULL AND app IN ('companion','system','system_snapshot','wake','management','computer','computer_effect'))
) NOT VALID;
