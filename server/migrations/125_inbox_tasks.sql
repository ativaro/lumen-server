-- Task text lives in the existing app_data object store; receipts stay with metadata.
CREATE TABLE inbox_tasks (
 id uuid PRIMARY KEY,
 owner_id uuid NOT NULL REFERENCES users(id),
 operation_id uuid NOT NULL,
 fingerprint text NOT NULL CHECK(fingerprint ~ '^[0-9a-f]{64}$'),
 title text NOT NULL CHECK(char_length(btrim(title)) BETWEEN 1 AND 300),
 due date,
 done boolean NOT NULL DEFAULT false,
 trashed boolean NOT NULL DEFAULT false,
 revision integer NOT NULL DEFAULT 1 CHECK(revision>=1),
 state text NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','ready')),
 body_target text NOT NULL REFERENCES storage_targets(id),
 body_key text NOT NULL UNIQUE,
 body_size integer NOT NULL CHECK(body_size BETWEEN 0 AND 48000),
 body_sha256 text NOT NULL CHECK(body_sha256 ~ '^[0-9a-f]{64}$'),
 created timestamptz NOT NULL DEFAULT now(),
 updated timestamptz NOT NULL DEFAULT now(),
 UNIQUE(owner_id,operation_id)
);
ALTER TABLE inbox_tasks ENABLE ROW LEVEL SECURITY;
CREATE POLICY inbox_task_owner ON inbox_tasks FOR ALL
 USING(owner_id=lumen_uid()) WITH CHECK(owner_id=lumen_uid());
GRANT SELECT,INSERT ON inbox_tasks TO lumen_app;
GRANT UPDATE(done,trashed,revision,state,updated) ON inbox_tasks TO lumen_app;
CREATE INDEX inbox_task_list ON inbox_tasks(owner_id,trashed,created DESC,id);

-- Same current-account/device share-lock fence used by existing native writes.
CREATE FUNCTION lumen_lock_inbox_task(device uuid) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=public,pg_temp AS $$
BEGIN
 IF device IS NULL THEN
  PERFORM 1 FROM users WHERE id=lumen_uid() AND active FOR SHARE;
 ELSE
  PERFORM 1 FROM devices d JOIN users u ON u.id=d.user_id
   WHERE d.id=device AND d.user_id=lumen_uid() AND NOT d.revoked AND u.active
   AND 'inbox'=ANY(d.capabilities)
   AND (d.kind!='mobile' OR EXISTS(SELECT 1 FROM sessions s WHERE s.device_id=d.id AND s.expires>now()))
   FOR SHARE OF d,u;
 END IF;
 IF NOT FOUND THEN RAISE EXCEPTION 'inbox permission revoked' USING ERRCODE='42501'; END IF;
END $$;
REVOKE ALL ON FUNCTION lumen_lock_inbox_task(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_lock_inbox_task(uuid) TO lumen_app;
