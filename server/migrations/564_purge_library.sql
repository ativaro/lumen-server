-- Emptying the library's and the rules' trash keeps the entry's id (561) and deletes its saved versions, and the
-- command and folder of a published app.
CREATE POLICY code_version_gone ON code_library_versions FOR DELETE
 USING(owner_id=lumen_uid() AND lumen_code_account_active());
GRANT DELETE ON code_library_versions TO lumen_app;
GRANT DELETE ON code_native_apps TO lumen_app;
