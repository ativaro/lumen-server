-- Lumen Bookmarks: the logo the service itself offers, fetched with the tile's check and empty again when the
-- address changes. `icon_type` is the image type read from the bytes.
ALTER TABLE bookmarks
    ADD COLUMN icon bytea CHECK (octet_length(icon) <= 524288),
    ADD COLUMN icon_type text CHECK (icon_type IN ('image/png', 'image/jpeg', 'image/gif', 'image/webp', 'image/x-icon', 'image/svg+xml'));
