-- Infrastructure app: a system can be a source (a cluster, a virtualisation, a cloud account):
-- what lies beneath it is recorded as members and shown under it. Additive.
ALTER TABLE infrastructure_systems ADD COLUMN source boolean NOT NULL DEFAULT false;

-- A member is a recorded entry like a fact: its title is the name, `member_group` what kind of
-- thing it is in the vendor's own word (nodes, services, volumes).
ALTER TABLE infrastructure_findings DROP CONSTRAINT infrastructure_findings_kind_check;
ALTER TABLE infrastructure_findings ADD CONSTRAINT infrastructure_findings_kind_check
 CHECK(kind IN ('finding','fact','member'));
ALTER TABLE infrastructure_findings
 ADD COLUMN member_group text NOT NULL DEFAULT '' CHECK(length(member_group)<=40);
