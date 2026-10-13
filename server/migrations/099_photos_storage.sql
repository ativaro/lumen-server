-- Photos has an explicit destination; existing file references remain unchanged.
ALTER TABLE storage_classes DROP CONSTRAINT storage_classes_name_check;
ALTER TABLE storage_classes ADD CHECK(name IN ('data','photos','app_data','backup','vault'));
