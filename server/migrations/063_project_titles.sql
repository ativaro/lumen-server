-- Keep workspace navigation and the versioned project root title consistent.
GRANT UPDATE(title) ON workspaces TO lumen_app;
CREATE POLICY workspace_title_update ON workspaces FOR UPDATE
 USING(lumen_role(id) IN ('manager','editor'))
 WITH CHECK(lumen_role(id) IN ('manager','editor'));
