CREATE TABLE shared_vaults (
 id uuid PRIMARY KEY, owner_id uuid NOT NULL REFERENCES users(id), title text NOT NULL CHECK(length(title) BETWEEN 1 AND 100),
 epoch integer NOT NULL DEFAULT 1, created timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE vault_members (
 vault_id uuid NOT NULL REFERENCES shared_vaults(id) ON DELETE CASCADE, user_id uuid NOT NULL REFERENCES users(id),
 name text NOT NULL, role text NOT NULL CHECK(role IN ('reader','editor')), PRIMARY KEY(vault_id,user_id)
);
CREATE FUNCTION lumen_vault_role(v uuid) RETURNS text LANGUAGE sql STABLE SECURITY DEFINER
SET search_path=public,pg_temp AS $$
 SELECT CASE WHEN s.owner_id=lumen_uid() THEN 'owner' ELSE m.role END
 FROM shared_vaults s LEFT JOIN vault_members m ON m.vault_id=s.id AND m.user_id=lumen_uid()
 JOIN users u ON u.id=lumen_uid() AND u.active WHERE s.id=v
$$;
REVOKE ALL ON FUNCTION lumen_vault_role(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_vault_role(uuid) TO lumen_app;
CREATE TABLE shared_vault_versions (
 id uuid PRIMARY KEY, vault_id uuid NOT NULL REFERENCES shared_vaults(id) ON DELETE CASCADE,
 epoch integer NOT NULL, parent uuid, current boolean NOT NULL DEFAULT false,
 sha256 text NOT NULL CHECK(sha256 ~ '^[0-9a-f]{64}$'), data bytea NOT NULL CHECK(octet_length(data) BETWEEN 12 AND 67108864),
 created timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX shared_vault_current ON shared_vault_versions(vault_id) WHERE current;
CREATE INDEX shared_vault_history ON shared_vault_versions(vault_id,created DESC);
ALTER TABLE shared_vaults ENABLE ROW LEVEL SECURITY;
ALTER TABLE vault_members ENABLE ROW LEVEL SECURITY;
ALTER TABLE shared_vault_versions ENABLE ROW LEVEL SECURITY;
CREATE POLICY shared_read ON shared_vaults FOR SELECT USING(owner_id=lumen_uid() OR lumen_vault_role(id) IS NOT NULL);
CREATE POLICY shared_create ON shared_vaults FOR INSERT WITH CHECK(owner_id=lumen_uid());
CREATE POLICY shared_change ON shared_vaults FOR UPDATE USING(owner_id=lumen_uid()) WITH CHECK(owner_id=lumen_uid());
CREATE POLICY member_read ON vault_members FOR SELECT USING(lumen_vault_role(vault_id) IS NOT NULL);
CREATE POLICY member_write ON vault_members FOR ALL USING(lumen_vault_role(vault_id)='owner') WITH CHECK(lumen_vault_role(vault_id)='owner');
CREATE POLICY shared_version_read ON shared_vault_versions FOR SELECT USING(
 lumen_vault_role(vault_id)='owner' OR (lumen_vault_role(vault_id) IS NOT NULL AND epoch=(SELECT epoch FROM shared_vaults WHERE id=vault_id))
);
CREATE POLICY shared_version_insert ON shared_vault_versions FOR INSERT WITH CHECK(
 lumen_vault_role(vault_id) IN ('owner','editor') AND epoch=(SELECT epoch FROM shared_vaults WHERE id=vault_id)
);
CREATE POLICY shared_version_update ON shared_vault_versions FOR UPDATE USING(lumen_vault_role(vault_id) IN ('owner','editor'));
CREATE POLICY shared_version_delete ON shared_vault_versions FOR DELETE USING(lumen_vault_role(vault_id)='owner');
GRANT SELECT,INSERT,UPDATE ON shared_vaults TO lumen_app;
GRANT SELECT,INSERT,UPDATE,DELETE ON vault_members,shared_vault_versions TO lumen_app;
