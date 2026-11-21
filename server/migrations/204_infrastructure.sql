-- Infrastructure app, step 1 (read only). Additive: new personal tables, no existing row changes.
-- A system is one of the owner's remote MCP connections; `tools` holds what its service last
-- declared (tool name -> read-only), the only source of what an infrastructure run may call.
CREATE TABLE infrastructure_systems (
 id uuid PRIMARY KEY,
 user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 connection_id uuid NOT NULL REFERENCES service_access(id) ON DELETE CASCADE,
 name text NOT NULL CHECK(length(name) BETWEEN 1 AND 80),
 kind text NOT NULL CHECK(kind IN ('virtualization','storage','firewall','switch','server','cloud')),
 location text NOT NULL DEFAULT '' CHECK(length(location)<=80),
 tools jsonb NOT NULL DEFAULT '{}',
 tools_seen timestamptz,
 created timestamptz NOT NULL DEFAULT now(),
 UNIQUE(user_id,connection_id)
);
ALTER TABLE infrastructure_systems ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_infrastructure_systems ON infrastructure_systems
 USING(user_id=lumen_uid()) WITH CHECK(user_id=lumen_uid());
GRANT SELECT,INSERT,UPDATE,DELETE ON infrastructure_systems TO lumen_app;

-- The tasks started in the app (a state check or a question). Every task of such a conversation
-- runs under the read-only guard.
CREATE TABLE infrastructure_tasks (
 task_id uuid PRIMARY KEY REFERENCES tasks(id) ON DELETE CASCADE,
 user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 kind text NOT NULL CHECK(kind IN ('check','ask')),
 created timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX infrastructure_tasks_recent ON infrastructure_tasks(user_id,created DESC);
ALTER TABLE infrastructure_tasks ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_infrastructure_tasks ON infrastructure_tasks
 USING(user_id=lumen_uid()) WITH CHECK(user_id=lumen_uid());
GRANT SELECT,INSERT ON infrastructure_tasks TO lumen_app;

-- What Lumen recorded: facts it read (inventory) and findings that need the owner.
CREATE TABLE infrastructure_findings (
 id uuid PRIMARY KEY,
 user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 system_id uuid REFERENCES infrastructure_systems(id) ON DELETE CASCADE,
 task_id uuid NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
 kind text NOT NULL CHECK(kind IN ('finding','fact')),
 area text NOT NULL CHECK(area IN ('compute','storage','network')),
 severity text NOT NULL CHECK(severity IN ('info','notice','important')),
 title text NOT NULL CHECK(length(title) BETWEEN 1 AND 200),
 body text NOT NULL CHECK(length(body)<=4000),
 sources jsonb NOT NULL DEFAULT '[]',
 created timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX infrastructure_findings_owner ON infrastructure_findings(user_id,created);
ALTER TABLE infrastructure_findings ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_infrastructure_findings ON infrastructure_findings
 USING(user_id=lumen_uid()) WITH CHECK(user_id=lumen_uid());
GRANT SELECT,INSERT,DELETE ON infrastructure_findings TO lumen_app;

-- Upgrade plans Lumen presented. In this step a plan is only shown.
CREATE TABLE infrastructure_plans (
 id uuid PRIMARY KEY,
 user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 system_id uuid REFERENCES infrastructure_systems(id) ON DELETE CASCADE,
 task_id uuid NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
 area text NOT NULL CHECK(area IN ('compute','storage','network')),
 title text NOT NULL CHECK(length(title) BETWEEN 1 AND 200),
 summary text NOT NULL CHECK(length(summary)<=4000),
 duration text NOT NULL CHECK(length(duration)<=100),
 risk text NOT NULL CHECK(risk IN ('low','medium','high')),
 rollback text NOT NULL CHECK(length(rollback)<=2000),
 steps jsonb NOT NULL,
 sources jsonb NOT NULL DEFAULT '[]',
 created timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX infrastructure_plans_owner ON infrastructure_plans(user_id,created DESC);
ALTER TABLE infrastructure_plans ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_infrastructure_plans ON infrastructure_plans
 USING(user_id=lumen_uid()) WITH CHECK(user_id=lumen_uid());
GRANT SELECT,INSERT,DELETE ON infrastructure_plans TO lumen_app;
