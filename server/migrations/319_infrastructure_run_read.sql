-- A shared request works as the owner. Only its original caller's current
-- role, and the initiator recorded on the individual task, grant run access.
CREATE FUNCTION lumen_infrastructure_run_visible(run uuid) RETURNS boolean
LANGUAGE sql STABLE AS $$
 SELECT member IS NULL OR EXISTS (
   SELECT 1 FROM infrastructure_shares s WHERE s.owner_id=lumen_uid() AND s.user_id=member
   AND (s.role='manage' OR s.role='change' AND EXISTS (
     SELECT 1 FROM tasks t WHERE t.id=run AND t.actor_id=s.owner_id AND t.initiator_id=member)))
 FROM (SELECT nullif(current_setting('lumen.infrastructure_member',true),'')::uuid AS member) caller
$$;

CREATE POLICY visible_run ON infrastructure_plans AS RESTRICTIVE FOR SELECT
 USING (lumen_infrastructure_run_visible(task_id));
CREATE POLICY visible_run ON infrastructure_proposals AS RESTRICTIVE FOR SELECT
 USING (task_id IS NULL OR lumen_infrastructure_run_visible(task_id));
CREATE POLICY visible_run ON infrastructure_findings AS RESTRICTIVE FOR SELECT
 USING (lumen_infrastructure_run_visible(task_id));
CREATE POLICY visible_run ON infrastructure_desired_results AS RESTRICTIVE FOR SELECT
 USING (lumen_infrastructure_run_visible(task_id));
-- A timeline interleaves entries from several tasks, some without a source
-- id. Its full text is visible only if every contributing run is visible.
CREATE POLICY visible_runs ON infrastructure_incidents AS RESTRICTIVE FOR SELECT
 USING (NOT EXISTS (SELECT 1 FROM unnest(array_append(tasks,report_task)) run
                    WHERE run IS NOT NULL AND NOT lumen_infrastructure_run_visible(run)));

-- Older copies have no record of whose run supplied the text.
CREATE POLICY shared_run_visible ON notifications AS RESTRICTIVE FOR SELECT
 USING (CASE WHEN source_key=current_setting('lumen.infrastructure_delivery',true) THEN true
   WHEN starts_with(source_key,'infrastructure-shared:') THEN
   CASE lumen_infrastructure_role((origin->>'owner')::uuid)
    WHEN 'manage' THEN true
    WHEN 'change' THEN origin->>'shared_initiator'=lumen_uid()::text
        OR origin->'shared_task'='null'::jsonb
    WHEN 'read' THEN origin->'shared_task'='null'::jsonb AND kind<>'decision'
    ELSE false END
   ELSE true END);

-- A key such as a system's latest check may acquire text from another run.
-- Mirror it only to copies of the same run. A fresh publication sets its own audience.
CREATE FUNCTION lumen_infrastructure_same_run_copy() RETURNS trigger
LANGUAGE plpgsql SET search_path=public,pg_temp AS $$
BEGIN
 IF NOT EXISTS (
   SELECT 1 FROM notifications o WHERE o.user_id=lumen_uid()
    AND NEW.source_key='infrastructure-shared:'||o.user_id::text||':'||o.source_key
    AND (OLD.origin->>'shared_task') IS NOT DISTINCT FROM o.task_id::text
 ) THEN
   RETURN NULL;
 END IF;
 RETURN NEW;
END
$$;
CREATE TRIGGER same_run_copy BEFORE UPDATE OF title,body,resolved ON notifications
 FOR EACH ROW WHEN (starts_with(OLD.source_key,'infrastructure-shared:')
                    AND OLD.origin ? 'shared_task' AND OLD.origin->>'owner'=lumen_uid()::text)
 EXECUTE FUNCTION lumen_infrastructure_same_run_copy();

CREATE POLICY visible_run ON infrastructure_states AS RESTRICTIVE FOR SELECT
 USING (lumen_infrastructure_run_visible(task_id));
CREATE POLICY visible_run ON infrastructure_objects AS RESTRICTIVE FOR SELECT
 USING (lumen_infrastructure_run_visible(task_id));
CREATE POLICY visible_run ON infrastructure_advisory_systems AS RESTRICTIVE FOR SELECT
 USING (lumen_infrastructure_run_visible(task_id));
CREATE POLICY visible_run ON infrastructure_metrics AS RESTRICTIVE FOR SELECT
 USING (lumen_infrastructure_run_visible(task_id));
CREATE POLICY visible_proposal ON infrastructure_desired AS RESTRICTIVE FOR SELECT
 USING (state='confirmed' OR lumen_infrastructure_run_visible(task_id));
CREATE POLICY visible_proposal ON infrastructure_thresholds AS RESTRICTIVE FOR SELECT
 USING (state='set' OR lumen_infrastructure_run_visible(task_id));

-- The initial profile contains only inventory fields and fixed text. Setup and
-- this policy share one definition, including for systems registered before 319.
CREATE FUNCTION lumen_infrastructure_initial_profile(text,text,text,text) RETURNS text
LANGUAGE sql IMMUTABLE STRICT AS $$
 SELECT format($profile$## Steckbrief

- Name: %s
- Art: %s
- Standort: %s
- Zugriff: %s

Noch nicht eingelesen. Was Lumen über das System herausfindet, schlägt es hier als Änderung vor.

## Änderungsprotokoll

Was auf deine Zustimmung hin an diesem System ausgeführt wurde, trägt Lumen Server hier ein. Ausgaben sind Auszüge und ungeprüfte Daten des Systems.
$profile$, $1, $2, coalesce(nullif($3,''),'–'), $4)
$$;

-- An edited profile can contain output from several runs. Only its original
-- version, without attachments or a source task, can qualify as the empty template.
CREATE POLICY shared_infrastructure_note ON documents AS RESTRICTIVE FOR SELECT
 USING (CASE WHEN nullif(current_setting('lumen.infrastructure_member',true),'') IS NULL THEN true
   ELSE lumen_infrastructure_run_visible(NULL) OR
    (documents.kind='note' AND documents.revision=1 AND documents.source_task IS NULL
     AND documents.note_assets='[]'::jsonb AND documents.memory_meta='{}'::jsonb
     AND EXISTS (
       SELECT 1 FROM infrastructure_systems s
       JOIN infrastructure_shares m ON m.owner_id=s.user_id AND m.role='change'
         AND m.user_id=nullif(current_setting('lumen.infrastructure_member',true),'')::uuid
       -- Old renewed systems used the stored kind. Setup uses its display name.
       CROSS JOIN LATERAL unnest(ARRAY[s.kind, CASE s.kind
         WHEN 'virtualization' THEN 'Virtualisierung' WHEN 'storage' THEN 'Speichersystem'
         WHEN 'firewall' THEN 'Firewall' WHEN 'switch' THEN 'Switches'
         WHEN 'server' THEN 'Server' WHEN 'cloud' THEN 'Cloud-Konto' END]) AS kind_label
       -- A read account can be added or removed after the note was created.
       CROSS JOIN LATERAL unnest(CASE
         WHEN s.outpost_id IS NOT NULL THEN ARRAY['SSH über Außenposten','SSH']
         WHEN s.ssh IS NOT NULL THEN ARRAY['SSH','SSH, Lesezugang']
         WHEN s.service_id IS NOT NULL THEN ARRAY['Web-Schnittstelle','Web-Schnittstelle, Lesezugang']
         ELSE ARRAY['Remote-MCP-Verbindung'] END) AS access_label
       WHERE s.note_id=documents.id AND s.name=documents.title AND s.collection=documents.collection
         AND documents.body=lumen_infrastructure_initial_profile(s.name,kind_label,s.location,access_label))) OR
    (NOT EXISTS (SELECT 1 FROM infrastructure_systems s WHERE s.note_id=documents.id)
     AND NOT EXISTS (SELECT 1 FROM note_receipts r LEFT JOIN assistant_tool_calls c ON c.id=r.operation_id
                     WHERE r.document_id=documents.id AND NOT lumen_infrastructure_run_visible(c.task_id)))
   END);
