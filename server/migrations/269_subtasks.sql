-- Teilaufträge (Zielbild, Punkt 6): Ein Lauf gibt eine abgegrenzte Arbeit an einen Teilauftrag weiter (`lumen_subtask`).
-- Der Teil ist ein gewöhnlicher Auftrag auf dem einen Lauf-Weg: eine eigene Zeile in `tasks` mit eigenem Gespräch
-- (`conversation_id`), eigener Engine-Sitzung und derselben Grenzregel. Dass er einem anderen Lauf zugeordnet ist, steht
-- nur hier und wird dort gelesen, wo Eigenschaften eines Auftrags ohnehin gelesen werden.
--  delegated_by          der Lauf, der den Teil angelegt hat (der Hauptlauf; Tiefe 1: ein Teil legt keine Teile an)
--  delegated_generation  die Generation des Hauptlaufs, in der er auf diesen Teil wartet; sie rückt mit, wenn der
--                        Hauptlauf nach einem Neustart in einer neuen Generation weiterläuft (`subtask::adopt`)
-- Nur neue Spalten: jede vorhandene Zeile liest sich als NULL, also als gewöhnlicher Auftrag; keine Zeile wird
-- umgeschrieben. Der Fremdschlüssel und die Prüfung gelten für neue und geänderte Zeilen; die vorhandenen sind
-- NULL, darum keine Prüfung der ganzen Tabelle unter Sperre (NOT VALID).
-- Sperre: Das erste ALTER TABLE nimmt ACCESS EXCLUSIVE auf `tasks`, und weil alle Migrationen in einer Transaktion laufen
-- (`migrate.rs`), gilt sie bis zu deren Ende: Lesen und Schreiben von `tasks` warten so lange. Es dauert so lange wie der
-- Aufbau des Teilindex (ein Durchlauf über `tasks`; alle vorhandenen Zeilen sind NULL und kommen nicht hinein) und das
-- Anlegen der Funktionen, bei der Größe von `tasks` Millisekunden (266 brauchte für 41.256 Zeilen so lange; die Größe von
-- `tasks` auf Prod ist nicht gemessen). Eine Reihenfolge, die das vermeidet, gibt es nicht: ADD COLUMN braucht die Sperre
-- und gibt sie erst mit der Transaktion frei, CREATE INDEX CONCURRENTLY geht nicht in einer Transaktion. Ist die Sperre
-- nicht sofort zu haben (eine lange offene Transaktion auf `tasks`), wartet das ALTER, und alle Zugriffe warten dahinter.
ALTER TABLE tasks ADD COLUMN delegated_by uuid, ADD COLUMN delegated_generation integer;
ALTER TABLE tasks ADD CONSTRAINT tasks_delegated_by_fkey FOREIGN KEY(delegated_by) REFERENCES tasks(id) NOT VALID;
ALTER TABLE tasks ADD CONSTRAINT tasks_delegation_check
 CHECK((delegated_by IS NULL) = (delegated_generation IS NULL) AND delegated_by IS DISTINCT FROM id) NOT VALID;
-- Wer wartet auf welchen Teil, und welche Teile eines Laufs sind noch offen.
CREATE INDEX tasks_delegated_by ON tasks(delegated_by) WHERE delegated_by IS NOT NULL;

-- Die Hilfsfunktionen laufen mit den Rechten des Aufrufers (kein SECURITY DEFINER): Die Zeilenregel von `tasks` gilt weiter,
-- wer einen Auftrag nicht lesen darf, bekommt von ihnen nichts. Der Suchpfad ist fest, EXECUTE hat nur die App-Rolle.

-- Was ein Lauf darf, hängt an seinem Hauptlauf: Ein Teilauftrag darf nichts, was sein Hauptlauf nicht darf. Wo Rechte oder
-- Grenzen an der Zeile eines Auftrags hängen (die Zustimmung einer Routine, das Gespräch der Infrastruktur-App, die Quellen
-- des Starts, das Budget, die Grenzregel), fragt man die Wurzel: den Hauptlauf eines Teils, für jeden anderen Auftrag ihn selbst.
CREATE FUNCTION lumen_root(task uuid) RETURNS uuid LANGUAGE sql STABLE
SET search_path=public,pg_temp AS $$
 SELECT coalesce(delegated_by,id) FROM tasks WHERE id=task
$$;

-- Hauptlauf und Teile sind für die Leitplanken eine Familie: Was der eine gelesen hat (fremde Inhalte, Privates), gilt für
-- den anderen, und der Auftragstext eines Teils ist kein Wort der Person. Die Familie eines Auftrags ist das ganze Gespräch
-- seiner Wurzel (ein Teil hat ein eigenes Gespräch) und alle Teile von dessen Zügen. Für einen Auftrag ohne Teile ist es
-- genau sein Gespräch wie bisher. Eine Definition; die Abfluss-Leitplanken fragen nur sie.
CREATE FUNCTION lumen_family(task uuid) RETURNS SETOF uuid LANGUAGE sql STABLE
SET search_path=public,pg_temp AS $$
 WITH base AS (SELECT conversation_id AS conversation FROM tasks WHERE id=lumen_root(task))
 SELECT t.id FROM tasks t JOIN base ON t.conversation_id=base.conversation
 UNION
 SELECT p.id FROM tasks p JOIN tasks m ON m.id=p.delegated_by JOIN base ON m.conversation_id=base.conversation
$$;

-- Der Auftragstext stammt von Lumen, nicht von der Person: bei einem geweckten Zug (der Text des Weckens, dazu
-- `engine_trace.woken`) und bei einem Teilauftrag (der Auftrag, den sein Hauptlauf schrieb). Eine Eigenschaft, an einer
-- Stelle definiert; wer wissen will, ob ein Text ein Wort der Person ist, fragt sie: die Abfluss-Leitplanke, das erneute
-- Ausführen, das Lernen am Ende eines Laufs.
CREATE FUNCTION lumen_wrote_text(t tasks) RETURNS boolean LANGUAGE sql STABLE
SET search_path=public,pg_temp AS $$
 SELECT jsonb_exists(coalesce(t.engine_trace,'{}'::jsonb),'woken') OR t.delegated_by IS NOT NULL
$$;
-- Ein anderer Lauf wartet auf das Ergebnis dieses Auftrags (heute: der Hauptlauf eines Teilauftrags). Sein Gespräch ist
-- die Arbeitsfläche dieses Laufs, nicht die der Person: Es wird nicht fortgesetzt, und das Scheitern geht an den Lauf,
-- der wartet, nicht an die Person.
CREATE FUNCTION lumen_awaited(t tasks) RETURNS boolean LANGUAGE sql STABLE
SET search_path=public,pg_temp AS $$
 SELECT t.delegated_by IS NOT NULL
$$;

-- Die Grenzregel (Schritte und Token, `taskexec_engine::LIMITS`) gilt für einen Lauf und die Teilaufträge, die er anlegte,
-- zusammen: Was die anderen der Familie verbraucht haben, steht an ihrem Auftrag (`engine_trace.spent`, vom Lauf bei jedem
-- Schritt aufgezeichnet) und zählt beim nächsten Lauf der Familie mit. Ein Auftrag ohne Teile hat keine anderen: nichts.
CREATE FUNCTION lumen_spent(task uuid) RETURNS TABLE(steps bigint, tokens bigint) LANGUAGE sql STABLE
SET search_path=public,pg_temp AS $$
 WITH root AS (SELECT lumen_root(task) AS id)
 SELECT coalesce(sum((t.engine_trace->'spent'->>'steps')::bigint),0)::bigint,
        coalesce(sum((t.engine_trace->'spent'->>'tokens')::bigint),0)::bigint
 FROM tasks t, root WHERE t.id<>task AND (t.id=root.id OR t.delegated_by=root.id)
$$;

REVOKE ALL ON FUNCTION lumen_root(uuid), lumen_family(uuid), lumen_wrote_text(tasks), lumen_awaited(tasks), lumen_spent(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_root(uuid), lumen_family(uuid), lumen_wrote_text(tasks), lumen_awaited(tasks), lumen_spent(uuid) TO lumen_app;
