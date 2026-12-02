-- Separate opt-in credential for a paired desktop's MCP clients.
ALTER TABLE devices ADD COLUMN program_hash text CHECK (program_hash IS NULL OR kind = 'desktop');
CREATE UNIQUE INDEX devices_program_hash ON devices(program_hash) WHERE program_hash IS NOT NULL;
