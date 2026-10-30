-- No implicit conversion: stop if a rule appeared after the empty-store audit.
DO $$
BEGIN
 IF to_regclass('public.inbox_rules') IS NOT NULL THEN
  IF EXISTS(SELECT FROM public.inbox_rules LIMIT 1) THEN
   RAISE EXCEPTION 'Inbox rules exist. Decide how to retain them before retiring the old rule store.';
  END IF;
  DROP TABLE public.inbox_rules;
 END IF;
END $$;
ALTER TABLE inbox_account_processing DROP COLUMN IF EXISTS polled_at;
