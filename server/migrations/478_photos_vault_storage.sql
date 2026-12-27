-- Photos and vaults start on the storage of user files, like application data did in 057.
-- A target somebody chose stays, and no stored object moves.
INSERT INTO storage_classes(name,target_id)
SELECT class,target_id FROM storage_classes, unnest(ARRAY['photos','vault']) AS class WHERE name='data'
ON CONFLICT DO NOTHING;
