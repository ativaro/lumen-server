ALTER TABLE tasks DROP CONSTRAINT tasks_persona_choice_check;
ALTER TABLE tasks ADD CONSTRAINT tasks_persona_choice_check
 CHECK(persona_choice IN ('','guide','professional','companion','challenger','maker','kate'));
