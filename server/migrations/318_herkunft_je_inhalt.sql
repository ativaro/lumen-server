-- Herkunft je Inhalt (Stufe 1): Ein Lauf, der nur Eigenes gelesen hat, gilt nicht als Lauf mit Fremdem. Bisher zählte jedes Lesen
-- von Notizen, Gedächtnis, Aufträgen und Läufen als fremd, auch wenn dort nur stand, was die Person oder ein sauberer Lauf
-- selbst geschrieben hat. Jetzt hängt das Merkmal am Inhalt. Fremd ist, was ein Lauf schrieb, der Fremdes gelesen hatte, und was
-- ohne erklärte Herkunft geschrieben wurde. Eigen ist, was eine Sitzung der Person oder ein Lauf ohne Fremdes neu schreibt.
--
--  documents.holds_foreign           die Notiz oder Erinnerung enthält Fremdes; einmal gesetzt, nie wieder zurückgenommen
--  note_versions.holds_foreign       dasselbe für jede Version; eine ältere Version behält ihr Merkmal
--  assistant_tool_calls.delivered_foreign
--                                    der Beleg lieferte Fremdes (nur Werkzeuge mit `reads_foreign: "content"`; die anderen
--                                    zählen weiter nach ihrem Namen in `lumen_run_foreign`). Jeder Aufruf seit dieser Migration
--                                    schreibt `true` oder `false`; NULL heißt: vor der Migration geschrieben, ohne Angabe
--                                    (Standard der Spalte ist keiner, es wird nichts nachgetragen)
--
-- Wer schreibt, erklärt sich mit `set_config('lumen.origin', …, true)`: `person` (der Inhalt ist eigen: eine Sitzung der Person oder
-- ein Lauf, dessen Familie nichts Fremdes gelesen hat) oder `foreign`. Nicht gesetzt oder anders gesetzt gilt als fremd:
-- ein Programm mit Gerätetoken, ein Import, ein vergessener Pfad. Das Merkmal kann ein Schreiber nur setzen, nie löschen.
--
-- Nur Hinzufügen: Die Spalten der Notizen haben den Standard `false`, `delivered_foreign` keinen (beide ohne Neuschreiben der
-- Tabelle). Die vorhandenen Zeilen bleiben, wie sie sind: Notizen gelten als eigen, ein Beleg ohne Angabe (NULL) nach der Regel in
-- `lumen_run_foreign`. Kein UPDATE, kein DELETE; weder `documents` noch `note_versions` noch `assistant_tool_calls` werden
-- umgeschrieben. Der Trigger prüft nur neue und geänderte Zeilen.
-- Sperre: Jedes ALTER TABLE nimmt ACCESS EXCLUSIVE auf seine Tabelle, und weil alle Migrationen in einer Transaktion laufen
-- (`migrate.rs`), gilt sie bis zu deren Ende (Millisekunden: eine Spalte mit festem oder ohne Standard braucht keinen Durchlauf
-- über die Tabelle, ein Index entsteht nicht). Ist die Sperre nicht sofort zu haben (eine lange offene Transaktion), wartet das
-- ALTER, und alle Zugriffe auf die Tabelle warten dahinter.
ALTER TABLE assistant_tool_calls ADD COLUMN delivered_foreign boolean;
ALTER TABLE documents ADD COLUMN holds_foreign boolean NOT NULL DEFAULT false;
ALTER TABLE note_versions ADD COLUMN holds_foreign boolean NOT NULL DEFAULT false;

-- Frühere Übernahmen behalten ihre bereits nachweisbare Herkunft auch ohne Nachtragen alter Zeilen.
CREATE FUNCTION lumen_document_foreign(d documents) RETURNS boolean LANGUAGE sql STABLE
SET search_path=public,pg_temp AS $$
 SELECT d.holds_foreign OR (d.data_owner).project_id IS NOT NULL
  OR lumen_chat_taken(d.id) OR strpos(d.body,'?app=inbox&')>0
  OR EXISTS(SELECT 1 FROM inbox_handoff_receipts h WHERE h.owner_id=lumen_uid() AND h.result->>'id'=d.id::text)
$$;
REVOKE ALL ON FUNCTION lumen_document_foreign(documents) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_document_foreign(documents) TO lumen_app;

-- Hat die Familie des Auftrags (`lumen_family`: sein Gespräch, die Teilaufträge seines Laufs und der Lauf, der ihm Arbeit gab)
-- Inhalt gelesen, der nicht der Person gehört? Das tut ein Lauf der Infrastruktur-App (sein erster Kontext nennt, was die Systeme
-- lieferten), ein Auftrag mit Anhängen oder Quellen, ein Lauf, den ein Ereignis von außen startete, ein abgeschlossener Beleg eines
-- Werkzeugs, das Fremdes liest (`foreign_tools`: die Namen mit `reads_foreign: true` im Werkzeugvertrag, die Funktion kennt ihn
-- nicht) oder eines, dessen Antwort Fremdes lieferte (`delivered_foreign`), und eine Antwort eines entfernten Dienstes, auch ihr
-- Fehler. Ein Beleg ohne Angabe (NULL, vor dieser Migration geschrieben) der sechs Werkzeuge, die bis dahin immer als fremd
-- zählten, zählt weiter als fremd: was ein laufendes Gespräch dort las, wird durch die Auslieferung nicht sauber. Die anderen
-- Werkzeuge, die jetzt nach Inhalt zählen, galten vorher nicht als fremd; ihre alten Belege bleiben, wie sie waren.
-- Was der Start in den Auftrag einspeiste (`tasks.context_sources`: Kennung und Revision der Notizen und Erinnerungen, die der
-- Server dem Modell vorab nannte, `memory_sources::record`), zählt, sobald eine davon Fremdes enthält oder nicht zu sehen ist
-- (gelöscht, nicht mehr freigegeben). Ein Auftrag der Art `memory_learning` bringt den Text eines Desktops ohne Belege mit, der
-- Fremdes gelesen haben kann: Er zählt als fremd, und was daraus als Erinnerung übernommen wird, trägt das Merkmal.
-- Eine Familie, deren Auftrag nicht zu sehen ist (es gibt ihn nicht, oder er gehört einer anderen Person), gilt als fremd: Was nicht
-- zu sehen ist, ist nicht als sauber bekannt. Eine Definition; die Abfluss-Leitplanke, „ohne Rückfrage“, die Wecken-Markierung,
-- die Übernahme von Notizen und jeder Schreiber, der `lumen.origin` erklärt, fragen nur sie. Sie gilt auch für Läufe vor dieser
-- Migration, denn Belege werden nie gelöscht. Läuft mit den Rechten des Aufrufers (kein SECURITY DEFINER): Die Zeilenregel von
-- `tasks` gilt weiter. Der Suchpfad ist fest, EXECUTE hat nur die App-Rolle.
CREATE FUNCTION lumen_run_foreign(run_task uuid, foreign_tools text[], known_tools text[], handed text[]) RETURNS boolean LANGUAGE sql STABLE
SET search_path=public,pg_temp AS $$
 SELECT NOT EXISTS(SELECT 1 FROM tasks WHERE id=run_task)
  OR EXISTS(SELECT 1 FROM infrastructure_tasks i WHERE i.task_id IN (SELECT lumen_family(run_task)))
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
REVOKE ALL ON FUNCTION lumen_run_foreign(uuid, text[], text[], text[]) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_run_foreign(uuid, text[], text[], text[]) TO lumen_app;

-- Das Merkmal einer Notiz oder Erinnerung: Wer Titel, Text, Pfad, Anhänge oder Merkmale des Gedächtnisses ändert oder neu anlegt,
-- ohne sich als `person` zu erklären, macht die Zeile fremd; was schon fremd war, bleibt es (auch bei einem Rückgängigmachen, einer
-- Wiederherstellung und einer Bearbeitung durch die Person). Wer von einer fremden Quelle kopiert, setzt das Merkmal beim Anlegen
-- selbst: Der Trigger sieht die Quelle nicht. Nur ein Setzen auf `true` wirkt; ein Schreiber kann es nicht zurücknehmen. Ein Eintrag
-- in einem gemeinsamen Bestand (einem Projekt) ist immer fremd.
CREATE FUNCTION lumen_document_origin() RETURNS trigger LANGUAGE plpgsql
SET search_path=public,pg_temp AS $$
BEGIN
 IF TG_OP='UPDATE' THEN
  NEW.holds_foreign := NEW.holds_foreign OR OLD.holds_foreign;
 END IF;
 -- Ein gemeinsamer Bestand (ein Projekt) bleibt streng: Das Merkmal kennt den Schreiber nicht, und in einem Projekt schreiben
 -- auch andere Mitglieder. Bis Stufe 2 gilt dort jede Notiz als fremd, auch eine, die erst später dorthin kommt.
 IF (NEW.data_owner).project_id IS NOT NULL THEN
  NEW.holds_foreign := true;
 END IF;
 IF (TG_OP='INSERT' OR (NEW.title,NEW.body,NEW.note_path,NEW.note_assets,NEW.memory_meta)
     IS DISTINCT FROM (OLD.title,OLD.body,OLD.note_path,OLD.note_assets,OLD.memory_meta))
    AND current_setting('lumen.origin',true) IS DISTINCT FROM 'person' THEN
  NEW.holds_foreign := true;
 END IF;
 RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION lumen_document_origin() FROM PUBLIC;
-- Ein Trigger vor dem Schreiben: Der Trigger der Versionen (`note_version`, nach dem Schreiben) sieht das fertige Merkmal.
CREATE TRIGGER note_origin BEFORE INSERT OR UPDATE ON documents
 FOR EACH ROW EXECUTE FUNCTION lumen_document_origin();

-- Eine Version trägt das Merkmal ihres Inhalts: die alte Fassung das alte, die neue das neue. Sonst unverändert (150).
CREATE OR REPLACE FUNCTION lumen_note_version() RETURNS trigger LANGUAGE plpgsql
 SECURITY DEFINER SET search_path=public,pg_temp AS $$
BEGIN
 IF NEW.kind!='note' THEN RETURN NEW; END IF;
 IF TG_OP='UPDATE' AND OLD.kind='note' AND NOT OLD.deleted AND
    (NEW.deleted OR (NEW.title,NEW.body,NEW.note_assets) IS DISTINCT FROM (OLD.title,OLD.body,OLD.note_assets)) THEN
  INSERT INTO note_versions(document_id,revision,title,body,note_assets,updated,holds_foreign)
   VALUES(OLD.id,OLD.revision,OLD.title,OLD.body,OLD.note_assets,OLD.updated,OLD.holds_foreign)
   ON CONFLICT DO NOTHING;
 END IF;
 IF NOT NEW.deleted AND (TG_OP='INSERT' OR OLD.deleted OR
    (NEW.title,NEW.body,NEW.note_assets) IS DISTINCT FROM (OLD.title,OLD.body,OLD.note_assets)) THEN
  INSERT INTO note_versions(document_id,revision,title,body,note_assets,updated,holds_foreign)
   VALUES(NEW.id,NEW.revision,NEW.title,NEW.body,NEW.note_assets,NEW.updated,NEW.holds_foreign)
   ON CONFLICT DO NOTHING;
 END IF;
 RETURN NEW;
END $$;
