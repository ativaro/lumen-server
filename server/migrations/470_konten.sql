-- Absenderprüfung: what Lumen found about the sender of one mail, by the signature of its original
-- (`mail_sender`): {"sender":address|null,"whole":bool}. NULL: not asked yet. Additive.
ALTER TABLE inbox_message_states ADD COLUMN sender_check jsonb;
GRANT UPDATE(sender_check) ON inbox_message_states TO lumen_app;

-- Dauerfreigabe: the question of `lumen_run_foreign`, with some calls of the run left out (`excused`,
-- `infrastructure_standing`): the reading lines of the approved task itself and checked mails of a sender the task
-- names. Then a task note that alone is foreign (`"foreign":"guide"`) counts as read by the person. With `excused`
-- NULL nothing is left out, and `lumen_run_foreign` is exactly that: one body, 354's.
CREATE FUNCTION lumen_run_foreign_besides(run_task uuid, foreign_tools text[], known_tools text[], handed text[], excused uuid[]) RETURNS boolean LANGUAGE sql STABLE
SET search_path=public,pg_temp AS $$
 SELECT NOT EXISTS(SELECT 1 FROM tasks WHERE id=run_task)
  OR lumen_infrastructure_unknown(ARRAY(SELECT lumen_family(run_task)))
  OR EXISTS(SELECT 1 FROM tasks t WHERE t.id IN (SELECT lumen_family(run_task))
   AND (t.attachments<>'[]'::jsonb OR t.context_ids<>'[]'::jsonb OR t.kind='memory_learning'
    OR jsonb_exists(t.engine_trace,'foreign') AND (excused IS NULL OR t.engine_trace->>'foreign' IS DISTINCT FROM 'guide')
    OR EXISTS(SELECT 1 FROM unnest(handed) prefix WHERE starts_with(t.prompt,prefix)
        OR EXISTS(SELECT 1 FROM jsonb_array_elements(t.said) s WHERE starts_with(s->>'text',prefix)))
    OR t.context_sources<>'[]'::jsonb AND EXISTS(SELECT 1 FROM jsonb_array_elements(t.context_sources) s
     WHERE NOT EXISTS(SELECT 1 FROM documents d WHERE NOT lumen_document_foreign(d) AND NOT d.deleted
      AND ((d.kind='note' AND d.ai_allowed) OR (d.kind='memory' AND d.confirmed)) AND d.id=CASE
      WHEN s->>'id' ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' THEN (s->>'id')::uuid END))
    OR EXISTS(SELECT 1 FROM routine_events e WHERE e.task_id=t.id)
    OR EXISTS(SELECT 1 FROM assistant_tool_calls c WHERE c.task_id=t.id
     AND (excused IS NULL OR c.id<>ALL(excused))
     AND (c.state='completed' AND (c.name=ANY(foreign_tools)
       OR c.delivered_foreign
       OR c.name<>ALL(known_tools) AND NOT jsonb_exists(c.source_revisions,'_remote_mcp')
       OR c.delivered_foreign IS NULL AND c.name IN ('lumen_news_since','lumen_conversation_read','lumen_notes_read',
        'lumen_notes_search','lumen_routine_history','lumen_tasks_list')
       OR c.name='lumen_projects_list' AND NOT coalesce(jsonb_exists(c.result,'holds_foreign'),false))
      OR jsonb_exists(c.source_revisions,'_remote_mcp') AND c.state IN ('completed','failed') AND c.result->>'status' IN ('success','error')))))
$$;
REVOKE ALL ON FUNCTION lumen_run_foreign_besides(uuid, text[], text[], text[], uuid[]) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_run_foreign_besides(uuid, text[], text[], text[], uuid[]) TO lumen_app;
-- Same signature, so its grants stay.
CREATE OR REPLACE FUNCTION lumen_run_foreign(run_task uuid, foreign_tools text[], known_tools text[], handed text[]) RETURNS boolean LANGUAGE sql STABLE
SET search_path=public,pg_temp AS $$ SELECT lumen_run_foreign_besides(run_task,foreign_tools,known_tools,handed,NULL) $$;
-- Dauerfreigabe: the cloud services among its systems, as they were when it was given; they know no restore point.
ALTER TABLE infrastructure_standing ADD COLUMN no_restore uuid[] NOT NULL DEFAULT '{}';
