-- Vertretung (decision 98.4): who looks after a Bestand hears of a Störung and of a waiting plan, and may ask to be woken.
-- A copy of a Mitteilung marked 'deputy' in its origin holds fixed sentences of the server only, so someone „mit Erlaubnis
-- ändern“ may see it without seeing any run; someone who only reads never does. Additive: one new table, one new
-- function, one function and one policy replaced; no existing row changes.

-- Being woken is the word of the person herself, per Bestand, off unless she says so; nobody else can switch it on.
CREATE TABLE infrastructure_share_wakes (
 owner_id uuid NOT NULL,
 user_id uuid NOT NULL,
 since timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(owner_id,user_id),
 FOREIGN KEY(owner_id,user_id) REFERENCES infrastructure_shares(owner_id,user_id) ON DELETE CASCADE
);
ALTER TABLE infrastructure_share_wakes ENABLE ROW LEVEL SECURITY;
CREATE POLICY infrastructure_share_wakes_read ON infrastructure_share_wakes FOR SELECT
 USING(lumen_infrastructure_role(owner_id) IS NOT NULL);
CREATE POLICY infrastructure_share_wakes_own ON infrastructure_share_wakes FOR INSERT
 WITH CHECK(user_id=lumen_uid() AND lumen_infrastructure_role(owner_id) IN ('change','manage'));
CREATE POLICY infrastructure_share_wakes_gone ON infrastructure_share_wakes FOR DELETE
 USING(user_id=lumen_uid() OR lumen_infrastructure_role(owner_id) IN ('owner','manage'));
GRANT SELECT,INSERT,DELETE ON infrastructure_share_wakes TO lumen_app;

DROP POLICY shared_run_visible ON notifications;
CREATE POLICY shared_run_visible ON notifications AS RESTRICTIVE FOR SELECT
 USING (CASE WHEN source_key=current_setting('lumen.infrastructure_delivery',true) THEN true
   WHEN starts_with(source_key,'infrastructure-shared:') THEN
   CASE lumen_infrastructure_role((origin->>'owner')::uuid)
    WHEN 'manage' THEN true
    WHEN 'change' THEN origin->>'shared_initiator'=lumen_uid()::text
        OR origin->'shared_task'='null'::jsonb OR origin ? 'deputy'
    WHEN 'read' THEN origin->'shared_task'='null'::jsonb AND kind<>'decision'
    ELSE false END
   ELSE true END);

-- A fixed copy, and the one that woke her, keeps its own words and follows the owner's notice when that is settled,
-- whatever her right is by then: it holds nothing of anyone, and one left open would ring once the right is back.
CREATE OR REPLACE FUNCTION lumen_infrastructure_mirror(k text) RETURNS void LANGUAGE sql SECURITY DEFINER
SET search_path=public,pg_temp AS $$
 UPDATE notifications c SET title=CASE WHEN c.origin ? 'deputy' THEN c.title ELSE o.title END,
  body=CASE WHEN c.origin ? 'deputy' THEN c.body ELSE o.body END,resolved=o.resolved,
  attention=c.attention AND o.attention AND NOT o.resolved,push_pending=c.push_pending AND NOT o.resolved,
  updated=clock_timestamp()
 FROM notifications o
 WHERE o.user_id=lumen_uid() AND o.source_key=k
  AND c.source_key='infrastructure-shared:'||lumen_uid()::text||':'||k AND c.user_id<>lumen_uid()
  -- The owner's words follow only to people who still get the Bestand's Mitteilungen, and a plan that waits for a yes
  -- only to who may give one.
  AND (c.origin ? 'deputy' OR EXISTS(SELECT 1 FROM infrastructure_shares s WHERE s.owner_id=lumen_uid() AND s.user_id=c.user_id
             AND s.notify AND (s.role<>'read' OR c.kind<>'decision')))
  AND CASE WHEN c.origin ? 'deputy' THEN c.resolved IS DISTINCT FROM o.resolved
      ELSE ROW(c.title,c.body,c.resolved) IS DISTINCT FROM ROW(o.title,o.body,o.resolved) END
$$;

-- A plan proposed for a Störfall or a Messwert is said in the Mitteilung there was, without reaching anyone again:
-- the fixed copies say it in their own words and keep the line that names who was informed.
CREATE FUNCTION lumen_infrastructure_reword(k text, words text) RETURNS void LANGUAGE sql SECURITY DEFINER
SET search_path=public,pg_temp AS $$
 UPDATE notifications c SET body=words||coalesce(substring(c.body from '\n\nInformiert: [^\n]*$'),''),updated=clock_timestamp()
 WHERE c.source_key='infrastructure-shared:'||lumen_uid()::text||':'||k AND c.user_id<>lumen_uid() AND c.origin ? 'deputy'
  AND EXISTS(SELECT 1 FROM infrastructure_shares s WHERE s.owner_id=lumen_uid() AND s.user_id=c.user_id AND s.role<>'read')
$$;
REVOKE ALL ON FUNCTION lumen_infrastructure_reword(text,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_infrastructure_reword(text,text) TO lumen_app;
