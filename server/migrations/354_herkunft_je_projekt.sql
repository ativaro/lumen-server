-- Herkunft je Projekt, wie bei den Notizen (318): `lumen_project_read` zählt nach Inhalt, dafür trägt das Projekt das Merkmal.
-- Fremd wird ein Projekt, dessen Name oder Notizen, oder Titel oder Notizen eines seiner Einträge, jemand schreibt, der sich
-- nicht als `person` erklärt (`lumen.origin`): ein Lauf, der Fremdes gelesen hat, auch nach ihrem Ja, ein gekoppeltes Programm,
-- ein vergessener Pfad. Einmal gesetzt, nie zurückgenommen.
-- Nur Hinzufügen: Die vorhandenen Zeilen bleiben, wie sie sind (`false`, also eigen). Kein UPDATE, kein DELETE.
ALTER TABLE project_collections ADD COLUMN holds_foreign boolean NOT NULL DEFAULT false;

CREATE FUNCTION lumen_project_origin() RETURNS trigger LANGUAGE plpgsql
SET search_path=public,pg_temp AS $$
BEGIN
 IF TG_OP='UPDATE' THEN
  NEW.holds_foreign := NEW.holds_foreign OR OLD.holds_foreign;
 END IF;
 IF (TG_OP='INSERT' OR (NEW.title,NEW.notes) IS DISTINCT FROM (OLD.title,OLD.notes))
    AND current_setting('lumen.origin',true) IS DISTINCT FROM 'person' THEN
  NEW.holds_foreign := true;
 END IF;
 RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION lumen_project_origin() FROM PUBLIC;
CREATE TRIGGER project_origin BEFORE INSERT OR UPDATE ON project_collections
 FOR EACH ROW EXECUTE FUNCTION lumen_project_origin();

-- Titel und Notizen der Einträge sind Texte des Projekts. AFTER: Ein Einfügen, das an ON CONFLICT hängen bleibt, markiert nichts.
CREATE FUNCTION lumen_project_item_origin() RETURNS trigger LANGUAGE plpgsql
SET search_path=public,pg_temp AS $$
BEGIN
 IF (TG_OP='INSERT' OR (NEW.title,NEW.notes) IS DISTINCT FROM (OLD.title,OLD.notes))
    AND current_setting('lumen.origin',true) IS DISTINCT FROM 'person' THEN
  UPDATE project_collections SET holds_foreign=true WHERE id=NEW.project_id AND NOT holds_foreign;
 END IF;
 RETURN NULL;
END $$;
REVOKE ALL ON FUNCTION lumen_project_item_origin() FROM PUBLIC;
CREATE TRIGGER project_item_origin AFTER INSERT OR UPDATE ON project_items
 FOR EACH ROW EXECUTE FUNCTION lumen_project_item_origin();

-- Belege von vor dieser Umstellung: `lumen_project_read` zählte nie als fremd und bleibt so. `lumen_projects_list` zählte immer
-- als fremd; ein Beleg davon, dessen Antwort noch kein `holds_foreign` nennt, zählt weiter als fremd, sonst würde ein laufendes
-- Gespräch durch die Auslieferung sauber. Er hat `delivered_foreign=false` und nicht NULL, darum entscheidet die gespeicherte
-- Antwort. Keine Zeile wird umgeschrieben. Sonst wie 324, nur diese eine Zeile kommt hinzu.
CREATE OR REPLACE FUNCTION lumen_run_foreign(run_task uuid, foreign_tools text[], known_tools text[], handed text[]) RETURNS boolean LANGUAGE sql STABLE
SET search_path=public,pg_temp AS $$
 SELECT NOT EXISTS(SELECT 1 FROM tasks WHERE id=run_task)
  OR lumen_infrastructure_unknown(ARRAY(SELECT lumen_family(run_task)))
  OR EXISTS(SELECT 1 FROM tasks t WHERE t.id IN (SELECT lumen_family(run_task))
   AND (t.attachments<>'[]'::jsonb OR t.context_ids<>'[]'::jsonb OR t.kind='memory_learning'
    OR jsonb_exists(t.engine_trace,'foreign')
    OR EXISTS(SELECT 1 FROM unnest(handed) prefix WHERE starts_with(t.prompt,prefix)
        OR EXISTS(SELECT 1 FROM jsonb_array_elements(t.said) s WHERE starts_with(s->>'text',prefix)))
    OR t.context_sources<>'[]'::jsonb AND EXISTS(SELECT 1 FROM jsonb_array_elements(t.context_sources) s
     WHERE NOT EXISTS(SELECT 1 FROM documents d WHERE NOT lumen_document_foreign(d) AND NOT d.deleted
      AND ((d.kind='note' AND d.ai_allowed) OR (d.kind='memory' AND d.confirmed)) AND d.id=CASE
      WHEN s->>'id' ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' THEN (s->>'id')::uuid END))
    OR EXISTS(SELECT 1 FROM routine_events e WHERE e.task_id=t.id)
    OR EXISTS(SELECT 1 FROM assistant_tool_calls c WHERE c.task_id=t.id
     AND (c.state='completed' AND (c.name=ANY(foreign_tools)
       OR c.delivered_foreign
       OR c.name<>ALL(known_tools) AND NOT jsonb_exists(c.source_revisions,'_remote_mcp')
       OR c.delivered_foreign IS NULL AND c.name IN ('lumen_news_since','lumen_conversation_read','lumen_notes_read',
        'lumen_notes_search','lumen_routine_history','lumen_tasks_list')
       OR c.name='lumen_projects_list' AND NOT coalesce(jsonb_exists(c.result,'holds_foreign'),false))
      OR jsonb_exists(c.source_revisions,'_remote_mcp') AND c.state IN ('completed','failed') AND c.result->>'status' IN ('success','error')))))
$$;
