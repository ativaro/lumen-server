-- Row security on events: the rule for a Drive recipient looked for the shared file with an OR over two text
-- comparisons, which no index serves. For each file event that neither an own nor a project right covered,
-- PostgreSQL could walk the whole files table (46 such events: 28 ms with old statistics, 3.7 s after ANALYZE).
-- Visibility is unchanged: the comparisons stay, and the rule only adds what they already imply.
--  - The two index probes: a text that is a UUID, read as one, finds the file by id or by family.
--  - The family probe only for a shared family, so a file with many versions is not read version by version
--    for each of its events.
--  - IS TRUE keeps the shared families a set that is built once per query; as a plain IN the planner may join it
--    and walk it for every event.
-- Only the rule changes, no row.
ALTER POLICY drive_shared_events ON events USING (
 (kind LIKE 'file.%' AND EXISTS (SELECT 1 FROM files f
   WHERE (f.id = (SELECT CASE WHEN pg_input_is_valid(events.payload->>'id','uuid') THEN (events.payload->>'id')::uuid END)
       OR f.family = (SELECT k.family
            FROM (SELECT CASE WHEN pg_input_is_valid(events.payload->>'family','uuid') THEN (events.payload->>'family')::uuid END AS family) k
            WHERE (k.family IN (SELECT s.family FROM lumen_drive_shared_families() s)) IS TRUE))
     AND (f.family IN (SELECT s.family FROM lumen_drive_shared_families() s)) IS TRUE
     AND f.data_owner = events.data_owner
     AND (f.id::text = events.payload->>'id' OR f.family::text = events.payload->>'family')))
 OR (kind LIKE 'folder.%' AND EXISTS (SELECT 1 FROM lumen_drive_shared_folders() f(id, data_owner)
   WHERE f.data_owner = events.data_owner AND f.id::text = events.payload->>'id'))
);
