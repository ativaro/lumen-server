-- A budget is something a person sets. The server's own disk carried the factory 100 GiB although nobody had
-- entered it; there the free space with its reserve is the brake. No budget is stored as the largest number the
-- earlier version still reads and takes in its form (8388607 GiB), so that version keeps running on this schema.
UPDATE storage_targets SET budget_bytes=9007198180999168 WHERE kind='local' AND budget_bytes=107374182400;
