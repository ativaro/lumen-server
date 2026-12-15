-- Der Erzeuger belegt die Herkunft des Auftragstexts. Jeder ausführende Worker belegt
-- seine Übergabe ohne Systemliste, auch für Folgezüge und Teile ohne eigenen App-Eintrag.
-- Alte Erzeuger oder eine Lücke in den Generationen bleiben unbekannt. In der ersten
-- Warteschlange ist noch kein Kontext übergeben worden. Kein Nachtragen im Bestand.
CREATE OR REPLACE FUNCTION lumen_infrastructure_unknown(family uuid[]) RETURNS boolean LANGUAGE sql STABLE
SET search_path=public,pg_temp AS $$
 SELECT EXISTS(SELECT 1 FROM infrastructure_tasks WHERE task_id=ANY(family))
 AND EXISTS(SELECT 1 FROM tasks t LEFT JOIN infrastructure_tasks i ON i.task_id=t.id
  WHERE t.id=ANY(family) AND (
   (i.task_id IS NOT NULL AND t.engine_trace->'infrastructure_origin' IS DISTINCT FROM 'true'::jsonb)
   OR (NOT (t.state='queued' AND t.generation=1 AND coalesce(t.engine_session,'')='')
       AND t.engine_trace->'infrastructure_context' IS DISTINCT FROM to_jsonb(t.generation))))
$$;
REVOKE ALL ON FUNCTION lumen_infrastructure_unknown(uuid[]) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_infrastructure_unknown(uuid[]) TO lumen_app;

-- Wie 318, nur der bisher pauschale Zweig der Infrastruktur-App ändert sich.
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
        'lumen_notes_search','lumen_routine_history','lumen_tasks_list'))
      OR jsonb_exists(c.source_revisions,'_remote_mcp') AND c.state IN ('completed','failed') AND c.result->>'status' IN ('success','error')))))
$$;
