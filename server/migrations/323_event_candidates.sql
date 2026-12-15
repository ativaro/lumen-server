-- A group message writes personal events for every member. Reject unrelated
-- rows before running the role functions for every member in every stream.
-- Keep both project destinations (158) and all possible Drive shares (275).
-- This only narrows the candidates. The existing policies still decide access.
CREATE POLICY event_candidates ON events AS RESTRICTIVE FOR SELECT TO lumen_app USING (
 owner_user_id = (SELECT lumen_uid()) OR owner_project_id IS NOT NULL OR project_id IS NOT NULL
 OR kind LIKE 'file.%' OR kind LIKE 'folder.%'
);
