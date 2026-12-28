-- First browser report, separate from both the person's choice and the strict delivery document.
ALTER TABLE notification_preferences ADD COLUMN language text CHECK (language IN ('de', 'en'));
