f.owner_user_id=library.owner_user_id
AND f.current AND f.purpose='user' AND NOT f.trashed AND f.mime=ANY($1) AND f.mime LIKE 'image/%'
AND (f.folder_id IN (SELECT id FROM folders)) IS TRUE
AND {due}
