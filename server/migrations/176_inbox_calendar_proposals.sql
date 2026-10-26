ALTER TABLE calendar_proposals ALTER COLUMN account_id DROP NOT NULL;
ALTER TABLE calendar_proposals ADD COLUMN native_calendar_id uuid REFERENCES inbox_calendars(id);
ALTER TABLE calendar_proposals ADD CHECK((account_id IS NULL)<>(native_calendar_id IS NULL));

CREATE INDEX inbox_attachment_receipt_file ON inbox_handoff_receipts(owner_id,(result->>'id'))
 WHERE result->>'source_id'=message_id::text;
