-- Lumen handelt („Stufen und Handeln“): per person and area what Lumen may change on its own in
-- its own runs (Wachdienst, Vorhaben): 'read' (nur lesen), 'confirm' (mit Ja ändern) or 'unasked'
-- (ohne Rückfrage). A missing row means 'confirm' everywhere, so no existing account becomes more
-- permissive without its own choice. The calendar offers no step without asking. `house_service`
-- names the person's remote MCP connection that is their house; the house level applies to it only.
CREATE TABLE action_levels (
 user_id uuid PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
 household text NOT NULL DEFAULT 'confirm' CHECK(household IN ('read','confirm','unasked')),
 mail text NOT NULL DEFAULT 'confirm' CHECK(mail IN ('read','confirm','unasked')),
 calendar text NOT NULL DEFAULT 'confirm' CHECK(calendar IN ('read','confirm')),
 tasks text NOT NULL DEFAULT 'confirm' CHECK(tasks IN ('read','confirm','unasked')),
 notes text NOT NULL DEFAULT 'confirm' CHECK(notes IN ('read','confirm','unasked')),
 files text NOT NULL DEFAULT 'confirm' CHECK(files IN ('read','confirm','unasked')),
 house_service uuid REFERENCES service_access(id) ON DELETE SET NULL,
 revision integer NOT NULL DEFAULT 1 CHECK(revision>=1),
 updated timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE action_levels ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_action_levels ON action_levels
 USING(user_id=lumen_uid()) WITH CHECK(user_id=lumen_uid());
GRANT SELECT,INSERT,UPDATE ON action_levels TO lumen_app;

-- One step Lumen took or proposes in its own run: exactly what it does (`step`), what taking it
-- back does (`undo`, required: a step without a way back never runs without asking) and its state.
-- The row is the receipt: it is written before anything is changed, and an unclear outcome is
-- never retried.
CREATE TABLE acts (
 id uuid PRIMARY KEY,
 user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 task_id uuid REFERENCES tasks(id) ON DELETE SET NULL,
 kind text NOT NULL CHECK(kind IN ('note','reminder','mail_sort','file','household')),
 area text NOT NULL CHECK(area IN ('household','mail','tasks','notes','files')),
 title text NOT NULL CHECK(char_length(title) BETWEEN 1 AND 200),
 why jsonb NOT NULL DEFAULT '[]' CHECK(jsonb_typeof(why)='array'),
 step jsonb NOT NULL CHECK(jsonb_typeof(step)='object'),
 undo jsonb NOT NULL DEFAULT '{}' CHECK(jsonb_typeof(undo)='object'),
 result jsonb NOT NULL DEFAULT '{}',
 asked boolean NOT NULL,
 state text NOT NULL CHECK(state IN ('proposed','declined','executing','done','failed','uncertain','undoing','undone','undo_failed')),
 error text NOT NULL DEFAULT '',
 created timestamptz NOT NULL DEFAULT now(),
 expires timestamptz NOT NULL DEFAULT now()+interval '7 days',
 decided timestamptz,
 undone timestamptz
);
CREATE INDEX acts_recent ON acts(user_id,created DESC);
CREATE INDEX acts_task ON acts(task_id) WHERE task_id IS NOT NULL;
ALTER TABLE acts ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_acts ON acts USING(user_id=lumen_uid()) WITH CHECK(user_id=lumen_uid());
GRANT SELECT,INSERT,UPDATE ON acts TO lumen_app;
