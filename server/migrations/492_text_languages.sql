-- The languages a person's scans and photos are read in, as Tesseract names them. NULL: never said, German.
-- English is always read and never kept.
ALTER TABLE document_preferences ADD COLUMN languages text[];

-- The list Tesseract takes for these people, the earlier one's languages first, each once, English last (it reads
-- figures and abbreviations). With the owner's rights: a shared file is read in its owner's and uploader's
-- languages, whose rows only they see.
CREATE FUNCTION lumen_text_languages(people uuid[]) RETURNS text
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
 SELECT coalesce(string_agg(code, '+' ORDER BY code = 'eng', first), 'deu+eng') FROM (
  SELECT code, min(ARRAY[person, place]) AS first
  FROM unnest(people) WITH ORDINALITY p(id, person)
  LEFT JOIN public.document_preferences d ON d.user_id = p.id
  CROSS JOIN LATERAL unnest(coalesce(d.languages, ARRAY['deu']) || 'eng'::text) WITH ORDINALITY l(code, place)
  WHERE p.id IS NOT NULL GROUP BY code) chosen
$$;
REVOKE ALL ON FUNCTION lumen_text_languages(uuid[]) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_text_languages(uuid[]) TO lumen_app;

-- A portion of the index takes the place of whatever it covers. While a file is read again, what was read before stays
-- until the new portion stands. Here and not in the program: the version before this one, should it be put back, only
-- inserts, and would read the same portion again forever.
CREATE FUNCTION lumen_section_replaces() RETURNS trigger
LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
 DELETE FROM public.document_sections WHERE file_id = NEW.file_id AND offset_start >= NEW.offset_start
  AND (NEW.payload->>'next_offset' IS NULL OR offset_start < (NEW.payload->>'next_offset')::int);
 RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION lumen_section_replaces() FROM PUBLIC;
CREATE TRIGGER document_sections_replace BEFORE INSERT ON document_sections
 FOR EACH ROW EXECUTE FUNCTION lumen_section_replaces();
