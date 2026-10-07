ALTER TABLE service_origins ADD COLUMN purpose text NOT NULL DEFAULT 'service' CHECK(purpose IN ('service','provider'));
ALTER TABLE service_origins DROP CONSTRAINT service_origins_pkey;
ALTER TABLE service_origins ADD PRIMARY KEY(origin,purpose);
