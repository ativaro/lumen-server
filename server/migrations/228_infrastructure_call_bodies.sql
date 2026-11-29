-- Infrastructure app: a changing call of a plan may carry a JSON body of up to 4 KiB that Lumen
-- wrote; the first changing line of a proposal is kept in `command` and `line`. Only the bounds
-- grow; no row is rewritten and every existing proposal stays valid.
ALTER TABLE infrastructure_proposals DROP CONSTRAINT infrastructure_proposals_command_check;
ALTER TABLE infrastructure_proposals ADD CONSTRAINT infrastructure_proposals_command_check
 CHECK(length(command)<=8000);
ALTER TABLE infrastructure_proposals DROP CONSTRAINT infrastructure_proposals_line_check;
ALTER TABLE infrastructure_proposals ADD CONSTRAINT infrastructure_proposals_line_check
 CHECK(length(line)<=8000);
