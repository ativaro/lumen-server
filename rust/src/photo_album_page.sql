WITH anchor AS MATERIALIZED (
 SELECT id,created FROM photo_albums WHERE id=$1
), page AS MATERIALIZED (
 SELECT a.* FROM photo_albums a
 WHERE ($3::boolean AND a.id=$1) OR (NOT $3 AND ($1::uuid IS NULL OR (a.created,a.id)<(SELECT created,id FROM anchor)))
 ORDER BY a.created DESC,a.id DESC LIMIT 61
), eligible AS MATERIALIZED (
 SELECT m.album_id,f.id,coalesce(f.taken,f.created AT TIME ZONE 'UTC') AS position_time,p.thumbnail_id IS NOT NULL AS processed
 FROM photo_album_items m JOIN page a ON a.id=m.album_id
 JOIN files f ON f.family=m.family AND f.data_owner=m.data_owner
 LEFT JOIN photos p ON p.file_id=f.id
 WHERE f.current AND f.purpose='user' AND f.mime=ANY($2) AND NOT f.trashed
 AND {tile} AND f.folder_id=ANY(ARRAY(SELECT lumen_photo_folders()))
), counts AS (
 SELECT album_id,count(*) AS n FROM eligible GROUP BY album_id
), covers AS (
 SELECT album_id,jsonb_agg(id ORDER BY position_time DESC,id DESC) FILTER(WHERE position<=4) AS ids
 FROM (SELECT *,row_number() OVER(PARTITION BY album_id ORDER BY position_time DESC,id DESC) AS position
       FROM eligible WHERE processed) ranked GROUP BY album_id
)
SELECT to_jsonb(a)||jsonb_build_object('can_write',lumen_data_role(a.data_owner) IN ('manager','editor'),'count',coalesce(c.n,0),'covers',coalesce(v.ids,'[]'))
FROM page a LEFT JOIN counts c ON c.album_id=a.id LEFT JOIN covers v ON v.album_id=a.id
ORDER BY a.created DESC,a.id DESC
