-- Infrastructure app: what a part needs to work, as the names of other parts or systems (the host
-- a virtual machine runs on, the volume it stores on, the switch it hangs on). Additive.
ALTER TABLE infrastructure_objects ADD COLUMN depends_on jsonb NOT NULL DEFAULT '[]'
 CHECK(jsonb_typeof(depends_on)='array' AND jsonb_array_length(depends_on)<=10);
