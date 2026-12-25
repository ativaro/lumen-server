-- Web Push: a browser she switched on is one more recipient of her Mitteilungen, beside her phones
-- (rust/src/web_push.rs). Only new tables and functions; nothing is rewritten.

-- The server's own key pair for the proof of RFC 8292, made at the first use: one row for the installation.
CREATE TABLE web_push_key (
    one boolean PRIMARY KEY DEFAULT true CHECK (one),
    public_key text NOT NULL,
    private_cipher text NOT NULL
);
ALTER TABLE web_push_key ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON web_push_key FROM PUBLIC, lumen_app;

-- One subscription for each signed-in browser. It goes with the session (logout, block, recovery), not when the
-- seven days of the session are over: she would hear nothing and not know why.
CREATE TABLE web_push_subscriptions (
    session_hash text PRIMARY KEY REFERENCES sessions(token_hash) ON DELETE CASCADE,
    user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    -- One browser belongs to one person at a time.
    endpoint_hash text NOT NULL UNIQUE,
    -- Address and keys as the browser gave them, encrypted.
    subscription_cipher text NOT NULL
);
CREATE INDEX web_push_subscriptions_user ON web_push_subscriptions (user_id);
ALTER TABLE web_push_subscriptions ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_web_push ON web_push_subscriptions USING (user_id = lumen_uid()) WITH CHECK (user_id = lumen_uid());
GRANT SELECT, INSERT, DELETE ON web_push_subscriptions TO lumen_app;

-- Whoever uses the browser now takes its address: the one before her is told nothing there again.
CREATE FUNCTION lumen_web_push_forget(address text) RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path = public, pg_temp AS $$
 DELETE FROM web_push_subscriptions WHERE endpoint_hash = address AND user_id <> lumen_uid()
$$;
REVOKE ALL ON FUNCTION lumen_web_push_forget(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_web_push_forget(text) TO lumen_app;

CREATE FUNCTION lumen_web_push_recipients() RETURNS TABLE (session_hash text, subscription_cipher text)
LANGUAGE sql SECURITY DEFINER SET search_path = public, pg_temp AS $$
 SELECT w.session_hash, w.subscription_cipher FROM web_push_subscriptions w
 JOIN users u ON u.id = w.user_id JOIN sessions s ON s.token_hash = w.session_hash AND s.user_id = w.user_id
 WHERE w.user_id = lumen_uid() AND u.active AND s.device_id IS NULL
$$;
REVOKE ALL ON FUNCTION lumen_web_push_recipients() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION lumen_web_push_recipients() TO lumen_app;
