-- The approval is bound to the existing tool call. Ordinary tool calls carry no decision.
ALTER TABLE assistant_tool_calls
    ADD COLUMN confirmation jsonb,
    ADD COLUMN decision_state text CHECK (decision_state IN ('pending','queued','declined','expired','unreachable','changed')),
    ADD COLUMN decision_generation integer,
    ADD COLUMN decision_expires timestamptz,
    ADD CONSTRAINT tool_decision_complete CHECK (
        num_nonnulls(confirmation, decision_state, decision_generation, decision_expires) IN (0,4));
CREATE INDEX assistant_tool_decision_pending ON assistant_tool_calls(task_id, decision_expires)
    WHERE decision_state = 'pending';
