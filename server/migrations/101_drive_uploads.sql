CREATE TABLE drive_uploads (
    id uuid PRIMARY KEY,
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    device_id uuid NOT NULL,
    workspace_id uuid NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    size bigint NOT NULL CHECK (size >= 0),
    received bigint NOT NULL DEFAULT 0 CHECK (received >= 0 AND received <= size),
    metadata jsonb NOT NULL,
    completed boolean NOT NULL DEFAULT false,
    updated timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX drive_uploads_workspace ON drive_uploads(workspace_id) WHERE NOT completed;
-- Transport bookkeeping is only accessed after device and workspace authorization.
REVOKE ALL ON drive_uploads FROM lumen_app;
