-- A meeting that rings reaches an iPhone as a call (Lumen Chat & Meet, PushKit): the VoIP token of the phone beside its
-- push token, encrypted the same way. Additive: one column; no row changes.
ALTER TABLE mobile_push_tokens ADD COLUMN voip_cipher text;
