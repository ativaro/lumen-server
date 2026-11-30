-- Infrastructure app, block 2g (first stage). Mehrere Admins in einem Bestand: the systems of one
-- person can be shared with further active accounts, each with one role: read ('read'), give a
-- yes to plans and actions ('change'), or also manage accesses, approvals and sharing ('manage').
-- It is the pattern of project and vault members, not a project membership: a project role never
-- gives a yes at a system. Every existing system stays with its person alone; nothing is shared
-- until that person (or someone who manages the Bestand) adds someone. Who gave a yes, an approval
-- or the emergency stop is kept by name. Additive: one new table, two functions, new columns with
-- defaults; no existing row changes.
CREATE TABLE infrastructure_shares (
 owner_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 role text NOT NULL CHECK(role IN ('read','change','manage')),
 -- Gets the Mitteilungen of this Bestand as well.
 notify boolean NOT NULL DEFAULT false,
 added_name text NOT NULL DEFAULT '' CHECK(length(added_name)<=200),
 added timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(owner_id,user_id),
 CHECK(owner_id<>user_id)
);
CREATE INDEX infrastructure_shares_member ON infrastructure_shares(user_id);

-- The caller's role in the Bestand of `o`: 'owner' for their own, else the role it was shared
-- with them, else NULL. Both accounts must be active.
CREATE FUNCTION lumen_infrastructure_role(o uuid) RETURNS text LANGUAGE sql STABLE SECURITY DEFINER
SET search_path=public,pg_temp AS $$
 SELECT CASE WHEN o=lumen_uid() THEN 'owner' ELSE s.role END
 FROM users me
 JOIN users them ON them.id=o AND them.active
 LEFT JOIN infrastructure_shares s ON s.owner_id=o AND s.user_id=me.id
 WHERE me.id=lumen_uid() AND me.active
$$;
REVOKE ALL ON FUNCTION lumen_infrastructure_role(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_infrastructure_role(uuid) TO lumen_app;

ALTER TABLE infrastructure_shares ENABLE ROW LEVEL SECURITY;
-- Everyone in a Bestand sees who else is in it; only the owner and those who manage it change it.
CREATE POLICY infrastructure_shares_read ON infrastructure_shares FOR SELECT
 USING(lumen_infrastructure_role(owner_id) IS NOT NULL);
CREATE POLICY infrastructure_shares_write ON infrastructure_shares FOR ALL
 USING(lumen_infrastructure_role(owner_id) IN ('owner','manage'))
 WITH CHECK(lumen_infrastructure_role(owner_id) IN ('owner','manage'));
GRANT SELECT,INSERT,UPDATE,DELETE ON infrastructure_shares TO lumen_app;

-- A Mitteilung of a shared Bestand reaches the people who get them as a copy of their own, under
-- the key 'infrastructure-shared:<owner>:<key>'. When the owner's notice changes (settled,
-- reworded), the copies of those who still get them follow. Only copies keyed with the caller's own
-- id are touched.
CREATE FUNCTION lumen_infrastructure_mirror(k text) RETURNS void LANGUAGE sql SECURITY DEFINER
SET search_path=public,pg_temp AS $$
 UPDATE notifications c SET title=o.title,body=o.body,resolved=o.resolved,
  attention=c.attention AND o.attention AND NOT o.resolved,push_pending=c.push_pending AND NOT o.resolved,
  updated=clock_timestamp()
 FROM notifications o
 WHERE o.user_id=lumen_uid() AND o.source_key=k
  AND c.source_key='infrastructure-shared:'||lumen_uid()::text||':'||k AND c.user_id<>lumen_uid()
  -- Only people who still get the Bestand's Mitteilungen, and a plan that waits for a yes only who may give one.
  AND EXISTS(SELECT 1 FROM infrastructure_shares s WHERE s.owner_id=lumen_uid() AND s.user_id=c.user_id AND s.notify
             AND (s.role<>'read' OR c.kind<>'decision'))
  AND ROW(c.title,c.body,c.resolved) IS DISTINCT FROM ROW(o.title,o.body,o.resolved)
$$;
REVOKE ALL ON FUNCTION lumen_infrastructure_mirror(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_infrastructure_mirror(text) TO lumen_app;

-- Who approved a task for a system (empty: before this stage, the owner).
ALTER TABLE infrastructure_guides
 ADD COLUMN approved_by uuid REFERENCES users(id) ON DELETE SET NULL,
 ADD COLUMN approved_name text NOT NULL DEFAULT '' CHECK(length(approved_name)<=200);
-- Who allowed a step to run without asking.
ALTER TABLE infrastructure_allowances
 ADD COLUMN granted_by uuid REFERENCES users(id) ON DELETE SET NULL;
-- Who gave a Dauerfreigabe (its name stands in granted_name).
ALTER TABLE infrastructure_standing
 ADD COLUMN granted_by uuid REFERENCES users(id) ON DELETE SET NULL;
-- Who switched the emergency stop last.
ALTER TABLE infrastructure_settings
 ADD COLUMN stopped_name text NOT NULL DEFAULT '' CHECK(length(stopped_name)<=200);
