-- The clock has no caller. Walk the same paths as lumen_photo_folders (439)
-- for all owners. The composite foreign key on files fixes the owner of each folder.
WITH RECURSIVE tree AS (
 SELECT f.id, f.data_owner, 1 AS depth
 FROM photo_libraries l JOIN file_folders f ON f.id=l.folder_id AND f.data_owner=l.data_owner
 WHERE l.enabled AND NOT f.trashed
 UNION ALL
 SELECT f.id, f.data_owner, t.depth+1
 FROM tree t JOIN file_folders f ON f.parent_id=t.id AND f.data_owner=t.data_owner
 WHERE NOT f.trashed AND t.depth<32
)
SELECT id FROM tree
