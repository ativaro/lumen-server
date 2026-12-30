-- The companion remains a Drive file, and becomes a tile again as soon as the still goes away.
(f.mime<>'video/quicktime' OR lower(right(f.name,4))<>'.mov' OR NOT EXISTS (
 SELECT FROM files still WHERE still.current AND NOT still.trashed AND still.purpose='user'
 AND still.mime IN ('image/jpeg','image/heic','image/heif') AND still.folder_id=f.folder_id
 AND lower(regexp_replace(still.name,'[.][^.]+$',''))=lower(left(f.name,-4))))
