-- Old tiles do not record who entered the address. A personal save can confirm it.
ALTER TABLE bookmarks ADD COLUMN personal_address boolean NOT NULL DEFAULT false;
