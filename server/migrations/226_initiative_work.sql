-- Vorhaben, an denen Lumen arbeitet: the state of Lumen's work on an existing initiative
-- (project_items.kind='initiative'). Additive: an initiative without a row here is unchanged and
-- becomes one Lumen works on only when its person says Yes to Lumen's proposal.
CREATE TABLE initiative_work (
 item_id uuid PRIMARY KEY,
 project_id uuid NOT NULL,
 -- The person Lumen works for; only they change it and read the history with contents.
 user_id uuid NOT NULL REFERENCES users(id),
 routine_id uuid NOT NULL UNIQUE REFERENCES routines(id),
 deadline timestamptz,
 deadline_note text NOT NULL DEFAULT '' CHECK(length(deadline_note)<=300),
 ends_at timestamptz NOT NULL,
 allowed text NOT NULL DEFAULT '' CHECK(length(allowed)<=1000),
 estimate text NOT NULL DEFAULT '' CHECK(length(estimate)<=300),
 plan jsonb NOT NULL CHECK(jsonb_typeof(plan)='array' AND jsonb_array_length(plan) BETWEEN 1 AND 12),
 plan_revision integer NOT NULL DEFAULT 1,
 plan_hash text NOT NULL,
 waiting_for text NOT NULL DEFAULT '' CHECK(length(waiting_for)<=300),
 waiting_until timestamptz,
 next_wake timestamptz,
 -- Decisions it waits for: [{"kind":"mail"|"calendar"|"plan","id":uuid}]; an answer wakes it.
 decisions jsonb NOT NULL DEFAULT '[]' CHECK(jsonb_typeof(decisions)='array'),
 outcome text NOT NULL DEFAULT '' CHECK(outcome IN ('','reached','abandoned','expired')),
 outcome_note text NOT NULL DEFAULT '' CHECK(length(outcome_note)<=1000),
 ended_at timestamptz,
 created timestamptz NOT NULL DEFAULT now(),
 updated timestamptz NOT NULL DEFAULT now(),
 FOREIGN KEY(item_id,project_id) REFERENCES project_items(id,project_id) ON DELETE CASCADE,
 CHECK((outcome='')=(ended_at IS NULL)),
 CHECK(deadline IS NULL OR deadline<=ends_at)
);
ALTER TABLE initiative_work ENABLE ROW LEVEL SECURITY;
-- Project members see plan and state; only the person Lumen works for changes it.
CREATE POLICY initiative_work_read ON initiative_work FOR SELECT USING(lumen_collection_role(project_id) IS NOT NULL);
CREATE POLICY initiative_work_insert ON initiative_work FOR INSERT WITH CHECK(user_id=lumen_uid() AND lumen_collection_role(project_id) IN ('manager','editor'));
CREATE POLICY initiative_work_update ON initiative_work FOR UPDATE USING(user_id=lumen_uid()) WITH CHECK(user_id=lumen_uid() AND lumen_collection_role(project_id) IN ('manager','editor'));
GRANT SELECT,INSERT,UPDATE ON initiative_work TO lumen_app;

-- A proposal Lumen made for a Vorhaben: to start one (from a conversation) or to change its plan.
-- Yes applies exactly the stored payload whose hash the person saw.
CREATE TABLE initiative_proposals (
 id uuid PRIMARY KEY,
 task_id uuid NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
 user_id uuid NOT NULL REFERENCES users(id),
 project_id uuid NOT NULL REFERENCES project_collections(id),
 -- The initiative it starts, attaches to or changes; a new one is created with this id on Yes.
 item_id uuid NOT NULL,
 kind text NOT NULL CHECK(kind IN ('start','plan')),
 payload jsonb NOT NULL,
 hash text NOT NULL,
 state text NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','applied','declined')),
 expires timestamptz NOT NULL DEFAULT now()+interval '7 days',
 created timestamptz NOT NULL DEFAULT now(),
 decided timestamptz
);
CREATE INDEX initiative_proposals_task ON initiative_proposals(task_id);
CREATE INDEX initiative_proposals_item ON initiative_proposals(item_id);
ALTER TABLE initiative_proposals ENABLE ROW LEVEL SECURITY;
CREATE POLICY initiative_proposals_own ON initiative_proposals FOR ALL USING(user_id=lumen_uid())
 WITH CHECK(user_id=lumen_uid() AND lumen_collection_role(project_id) IN ('manager','editor'));
GRANT SELECT,INSERT,UPDATE ON initiative_proposals TO lumen_app;

-- The routine that wakes a Vorhaben: one per initiative, at its own deadlines, at the person's
-- answer and at its last day.
-- 225 (Wachdienst) set these checks with its own value; this migration keeps every value so far.
ALTER TABLE routines DROP CONSTRAINT routines_template_check;
ALTER TABLE routines ADD CONSTRAINT routines_template_check
 CHECK(template IN ('','morning_overview','day_watch','initiative'));
ALTER TABLE routines DROP CONSTRAINT routines_template_schedule;
ALTER TABLE routines ADD CONSTRAINT routines_template_schedule
 CHECK(template='' OR kind='assistant' AND (template='morning_overview' AND trigger='schedule'
  OR template='day_watch' AND trigger='interval' OR template='initiative' AND project_item_id IS NOT NULL));
CREATE UNIQUE INDEX routines_one_initiative ON routines(project_item_id) WHERE template='initiative';
