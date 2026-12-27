-- Origin of the entries of Devices & contracts, as for notes (318) and projects (354): `lumen_household_list` counts by
-- content, so the entry carries the mark. An entry becomes foreign when its title, provider, reference or notes are
-- written by someone who does not declare herself as `person` (`lumen.origin`: a run that had read foreign content, also
-- after her permission, a program, a forgotten path) or who is not the entry's owner (another who may write there,
-- also once the share has ended). Once set, never taken back.
-- Only adds: the rows that stand stay as they are (`false`, so hers). No UPDATE, no DELETE.
ALTER TABLE household ADD COLUMN holds_foreign boolean NOT NULL DEFAULT false;

CREATE FUNCTION lumen_household_origin() RETURNS trigger LANGUAGE plpgsql
SET search_path=public,pg_temp AS $$
BEGIN
 IF TG_OP='UPDATE' THEN
  NEW.holds_foreign := NEW.holds_foreign OR OLD.holds_foreign;
 END IF;
 IF (TG_OP='INSERT' OR (NEW.title,NEW.provider,NEW.reference,NEW.notes) IS DISTINCT FROM (OLD.title,OLD.provider,OLD.reference,OLD.notes))
    AND (current_setting('lumen.origin',true) IS DISTINCT FROM 'person' OR lumen_uid() IS DISTINCT FROM (NEW.data_owner).user_id) THEN
  NEW.holds_foreign := true;
 END IF;
 RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION lumen_household_origin() FROM PUBLIC;
CREATE TRIGGER household_origin BEFORE INSERT OR UPDATE ON household
 FOR EACH ROW EXECUTE FUNCTION lumen_household_origin();
