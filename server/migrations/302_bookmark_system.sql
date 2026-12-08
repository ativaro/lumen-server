-- Lumen Bookmarks: the Infrastructure system a tile stands for, so that the page shows that system's Messwerte
-- on it. Nothing is measured twice; removing the system leaves the tile.
ALTER TABLE bookmarks ADD COLUMN system_id uuid REFERENCES infrastructure_systems(id) ON DELETE SET NULL;
