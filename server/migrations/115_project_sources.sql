-- Original access remains storage/RLS based; project membership adds no source grant.
CREATE TABLE project_web_links (
 id uuid PRIMARY KEY, workspace_id uuid NOT NULL REFERENCES workspaces(id),
 owner_id uuid NOT NULL REFERENCES users(id),
 title text NOT NULL CHECK(length(btrim(title)) BETWEEN 1 AND 200),
 url text NOT NULL CHECK(length(url) BETWEEN 1 AND 4096 AND url ~ '^https?://'),
 revision integer NOT NULL DEFAULT 1 CHECK(revision>=1),
 created timestamptz NOT NULL DEFAULT now(), updated timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE project_web_links ENABLE ROW LEVEL SECURITY;
CREATE POLICY source_read ON project_web_links FOR SELECT USING(lumen_role(workspace_id) IS NOT NULL);
CREATE POLICY source_write ON project_web_links FOR ALL
 USING(owner_id=lumen_uid() AND lumen_role(workspace_id) IN ('manager','editor'))
 WITH CHECK(owner_id=lumen_uid() AND lumen_role(workspace_id) IN ('manager','editor'));
GRANT SELECT,INSERT,UPDATE ON project_web_links TO lumen_app;
ALTER TABLE project_collection_links DROP CONSTRAINT project_collection_links_kind_check;
ALTER TABLE project_collection_links ADD CONSTRAINT project_collection_links_kind_check
 CHECK(kind IN ('file','note','conversation','task','project_task','folder','url'));

-- Progress can change result without bumping the task-operation revision.
ALTER TABLE tasks ADD COLUMN context_revision integer NOT NULL DEFAULT 1 CHECK(context_revision>=1);
CREATE FUNCTION lumen_context_revision() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF ROW(NEW.prompt,NEW.result,NEW.state,NEW.kind,NEW.title,NEW.workspace_id,NEW.conversation_id)
 IS DISTINCT FROM ROW(OLD.prompt,OLD.result,OLD.state,OLD.kind,OLD.title,OLD.workspace_id,OLD.conversation_id) THEN
  NEW.context_revision := OLD.context_revision+1;
 ELSE
  NEW.context_revision := OLD.context_revision;
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER task_context_revision BEFORE UPDATE ON tasks FOR EACH ROW EXECUTE FUNCTION lumen_context_revision();
