-- A commit that carries a NOTIFY takes PostgreSQL's one notification lock before its log flush and holds it until the
-- flush is done: every commit with an event, an outbox row or a change of access waited for the one ahead of it, and
-- held its connection meanwhile (116 of 119 waiting sessions in the 70-person probe). The triggers now leave their hint
-- in an unlogged table instead, which becomes visible with the commit and with nothing before it, and one sender per
-- API process (rust/src/hints.rs) takes what is there every few milliseconds and notifies it in a transaction that
-- writes no log, so it holds the lock for moments and the commits behind it run side by side. What is notified, and
-- whom it concerns, is exactly what the triggers notified before (287, 289, 306): the hint carries the same channel and
-- the same text. A hint gives no right, and a lost one only costs time: the streams and the worker still look by
-- themselves. Additions and three replaced functions, no row changes.
-- procrastinate's own triggers, `lumen_push` and the vault channels still notify inside their commit; they are
-- far fewer than events. Route them through `lumen_hint` if a probe shows them waiting.
CREATE UNLOGGED TABLE commit_hints (channel text NOT NULL, payload text NOT NULL);
REVOKE ALL ON commit_hints FROM PUBLIC;

-- Leaving a hint is open to the app role without a right on the table.
CREATE FUNCTION lumen_hint(channel text, payload text) RETURNS void LANGUAGE sql SECURITY DEFINER
SET search_path=pg_catalog,pg_temp AS $$
 INSERT INTO public.commit_hints VALUES(channel,payload)
$$;
REVOKE ALL ON FUNCTION lumen_hint(text,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_hint(text,text) TO lumen_app;

-- The sender's one statement: take every hint that is committed and notify it, both or neither. Identical hints of
-- one pass are notified once (PostgreSQL's own rule within a transaction). Only the owner calls it.
CREATE FUNCTION lumen_hints_send() RETURNS integer LANGUAGE plpgsql SET search_path=pg_catalog,pg_temp AS $$
DECLARE sent integer;
BEGIN
 WITH gone AS (DELETE FROM public.commit_hints RETURNING channel,payload)
 SELECT count(*) INTO sent FROM (SELECT pg_notify(channel,payload) FROM gone) AS notified;
 RETURN sent;
END $$;
REVOKE ALL ON FUNCTION lumen_hints_send() FROM PUBLIC;

CREATE OR REPLACE FUNCTION lumen_events_added() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog,pg_temp AS $$
BEGIN
 -- "<lowest new id>[ <account>...]". A notification takes less than 8000 bytes: past 200 accounts nobody is named.
 PERFORM public.lumen_hint('lumen_events', min(id)::text || coalesce(
   CASE WHEN bool_and(owner_user_id IS NOT NULL AND owner_project_id IS NULL
                      AND kind NOT LIKE 'file.%' AND kind NOT LIKE 'folder.%')
         AND count(DISTINCT owner_user_id)<=200
        THEN ' ' || string_agg(DISTINCT owner_user_id::text, ' ') END, ''))
 FROM added HAVING count(*)>0;
 RETURN NULL;
END $$;

CREATE OR REPLACE FUNCTION lumen_access_changed() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog,pg_temp AS $$
BEGIN
 PERFORM public.lumen_hint('lumen_events', '');
 RETURN NULL;
END $$;

CREATE OR REPLACE FUNCTION lumen_work_waiting() RETURNS trigger LANGUAGE plpgsql SET search_path=pg_catalog,pg_temp AS $$
BEGIN
 PERFORM public.lumen_hint('lumen_outbox', '');
 RETURN NULL;
END $$;
