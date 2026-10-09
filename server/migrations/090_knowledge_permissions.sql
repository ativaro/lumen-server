-- AI consent remains separate from note replication. Existing grants stay explicit.
ALTER TABLE documents ADD COLUMN ai_override boolean;
UPDATE documents SET ai_override=true WHERE kind='note' AND ai_allowed;
CREATE TABLE knowledge_permissions (
 workspace_id uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
 collection text NOT NULL CHECK(length(collection) BETWEEN 1 AND 512),
 allowed boolean,
 edit_notes boolean NOT NULL DEFAULT false CHECK(NOT edit_notes OR allowed IS TRUE),
 revision integer NOT NULL DEFAULT 1,
 updated_by uuid NOT NULL REFERENCES users(id),
 updated timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(workspace_id,collection)
);
ALTER TABLE knowledge_permissions ENABLE ROW LEVEL SECURITY;
CREATE POLICY knowledge_permissions_read ON knowledge_permissions FOR SELECT
 USING(lumen_role(workspace_id) IS NOT NULL);
CREATE POLICY knowledge_permissions_write ON knowledge_permissions FOR ALL
 USING(lumen_role(workspace_id)='manager') WITH CHECK(lumen_role(workspace_id)='manager');
GRANT SELECT,INSERT,UPDATE,DELETE ON knowledge_permissions TO lumen_app;

CREATE FUNCTION lumen_note_permission() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE folder text; inherited boolean;
BEGIN
 IF NEW.kind='note' THEN
  IF TG_OP='UPDATE' AND NEW.ai_allowed IS DISTINCT FROM OLD.ai_allowed
     AND NEW.ai_override IS NOT DISTINCT FROM OLD.ai_override THEN
   NEW.ai_override := NEW.ai_allowed;
  END IF;
  folder := CASE WHEN strpos(NEW.note_path,'/')>0 THEN regexp_replace(NEW.note_path,'/[^/]*$','') ELSE '' END;
  SELECT allowed INTO inherited FROM knowledge_permissions
   WHERE workspace_id=NEW.workspace_id AND allowed IS NOT NULL
   AND (collection=folder OR starts_with(folder,collection||'/'))
   ORDER BY length(collection) DESC LIMIT 1;
  NEW.ai_allowed := COALESCE(NEW.ai_override,inherited,false);
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER note_permission BEFORE INSERT OR UPDATE ON documents
 FOR EACH ROW EXECUTE FUNCTION lumen_note_permission();

ALTER TABLE proposals DROP CONSTRAINT proposals_state_check;
ALTER TABLE proposals ADD CONSTRAINT proposals_state_check
 CHECK(state IN ('pending','applied','revoked','undone'));

ALTER TABLE proposals ADD COLUMN applied_automatically boolean NOT NULL DEFAULT false;
