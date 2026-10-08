ALTER TABLE proposals ADD COLUMN operation text NOT NULL DEFAULT 'remember'
 CHECK(operation IN ('remember','forget'));
ALTER TABLE assistant_tool_calls ADD COLUMN source_revisions jsonb NOT NULL DEFAULT '{}'
 CHECK(jsonb_typeof(source_revisions)='object');
