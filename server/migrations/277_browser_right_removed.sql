-- Lumen's own browser path is gone (user decisions of 05.12.2026): a browser is an MCP program on the person's
-- own computer, connected like any service. The device right of the old path goes with it; a device that kept
-- it could no longer have its rights saved. Only switching it on again with an earlier release gives it back.
-- A right nothing reads any more changes no other right, so no permission revision moves and nothing bound to
-- one ends.
UPDATE devices SET capabilities=array_remove(capabilities,'browser') WHERE 'browser'=ANY(capabilities);
UPDATE device_pairings SET capabilities=array_remove(capabilities,'browser') WHERE 'browser'=ANY(capabilities);
