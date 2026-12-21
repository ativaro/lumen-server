-- A run she asks Lumen from a chat can be about one message of it („Mach das“): its number, so that what the run does
-- shows under that message. A follow-up question continues the conversation and with it the message. Nothing is
-- rewritten; runs of before are about none.
ALTER TABLE chat_runs ADD COLUMN about bigint CHECK (about > 0);

-- What a step of such a run made is recorded as made from that message (`chat_links::made_by_step`); taking the step
-- back takes the record along (`chat_links::unmake`). Only a record of a thing one of her own steps made: what she
-- recorded by hand stays (migration 370 keeps the other kinds, `lumen_chat_taken` rests on them).
CREATE POLICY chat_links_taken_back ON chat_links FOR DELETE
    USING (how = 'made' AND added_by = lumen_uid() AND EXISTS (SELECT 1 FROM acts a
        WHERE a.user_id = lumen_uid() AND a.state = 'done'
          AND a.undo -> 'made' ->> 'kind' = chat_links.kind AND a.undo -> 'made' ->> 'id' = chat_links.resource_id::text));
