-- calendar_visible (164) includes every calendar with a non-null role.
-- Apply the original event roles once per calendar, still excluding pending
-- invitations and archived calendars even if the calendar itself is visible.
ALTER POLICY calendar_events_visible ON inbox_calendar_events USING (
 calendar_id=ANY(ARRAY(SELECT id FROM inbox_calendars
                       WHERE lumen_calendar_role(id) IN ('owner','editor','reader')))
);

-- As for files in 503, the owner foreign keys guarantee that the destinations
-- are exactly the owners with a non-null role. Additional Drive share policies
-- and WITH CHECK are unchanged.
ALTER POLICY read_rows ON file_folders USING (data_owner=ANY(ARRAY(SELECT lumen_data_destinations())));
ALTER POLICY write_rows ON file_folders USING (data_owner=ANY(ARRAY(
 SELECT owner FROM (SELECT lumen_data_destinations() AS owner) d
 WHERE lumen_data_role(owner) IN ('manager','editor')
)));
