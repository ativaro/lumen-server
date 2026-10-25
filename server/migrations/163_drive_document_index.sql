-- Rebuildable document derivatives, never changes existing sources or grants.
CREATE TABLE document_preparations (
 file_id uuid PRIMARY KEY REFERENCES files(id) ON DELETE CASCADE,
 version integer NOT NULL,
 sha256 text,
 reader integer NOT NULL,
 state text NOT NULL CHECK(state IN ('queued','partial','complete','unsupported','failed','budget')),
 next_offset integer NOT NULL DEFAULT 0 CHECK(next_offset>=0),
 resume jsonb,
 bytes bigint NOT NULL DEFAULT 0 CHECK(bytes>=0),
 error_code text,
 updated timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE document_sections (
 file_id uuid NOT NULL REFERENCES document_preparations(file_id) ON DELETE CASCADE,
 offset_start integer NOT NULL CHECK(offset_start>=0),
 payload jsonb NOT NULL CHECK(jsonb_typeof(payload)='object' AND jsonb_typeof(payload->'text')='string'
                            AND char_length(payload->>'text')<=60000),
 search tsvector GENERATED ALWAYS AS (to_tsvector('simple',payload->>'text')) STORED,
 PRIMARY KEY(file_id,offset_start)
);
CREATE INDEX document_sections_search ON document_sections USING gin(search);
CREATE TABLE document_preferences (
 user_id uuid PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
 enabled boolean NOT NULL DEFAULT true,
 revision integer NOT NULL DEFAULT 1
);
ALTER TABLE document_preparations ENABLE ROW LEVEL SECURITY;
ALTER TABLE document_sections ENABLE ROW LEVEL SECURITY;
ALTER TABLE document_preferences ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_document_preferences ON document_preferences FOR ALL
 USING(user_id=lumen_uid()) WITH CHECK(user_id=lumen_uid());
CREATE POLICY readable_document_preparation ON document_preparations FOR SELECT USING(
 EXISTS(SELECT 1 FROM files f WHERE f.id=file_id AND f.current AND NOT f.trashed AND f.purpose='user'
        AND f.version=document_preparations.version
        AND f.sha256 IS NOT DISTINCT FROM document_preparations.sha256)
 AND coalesce((SELECT enabled FROM document_preferences WHERE user_id=lumen_uid()),true)
);
CREATE POLICY readable_document_section ON document_sections FOR SELECT USING(
 EXISTS(SELECT 1 FROM document_preparations p WHERE p.file_id=document_sections.file_id)
);
GRANT SELECT ON document_preparations,document_sections TO lumen_app;
GRANT SELECT,INSERT,UPDATE ON document_preferences TO lumen_app;
CREATE TABLE document_exports (
 operation_id uuid PRIMARY KEY,
 user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 request_hash text NOT NULL,
 file_id uuid NOT NULL REFERENCES files(id) ON DELETE CASCADE,
 report jsonb NOT NULL,
 created timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE document_exports ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_document_export ON document_exports FOR ALL
 USING(user_id=lumen_uid()) WITH CHECK(user_id=lumen_uid());
GRANT SELECT,INSERT ON document_exports TO lumen_app;
