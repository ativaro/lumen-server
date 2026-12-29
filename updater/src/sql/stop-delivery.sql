-- Only on the restored database, before *any* Lumen process may read it.
-- A crash after a remote acknowledgement and before our commit is indistinguishable
-- from a crash before delivery. Never retry either on the strength of the dump.
BEGIN;
SET LOCAL search_path = public, pg_catalog;

-- inbox_send::due, including scheduled mail already picked up by a previous worker.
UPDATE mail_drafts
   SET state=CASE WHEN state='sending' THEN 'uncertain' ELSE 'pending' END,
       scheduled_at=NULL, approved_revision=NULL, approved_device=NULL,
       approved_device_revision=NULL, account_revision=NULL, revision=revision+1
 WHERE state IN ('queued','scheduled','sending');

-- taskexec_inbox records the current mailbox head when no cursor is present.
-- Otherwise even a completed analysis can publish a second notice after restore.
UPDATE inbox_account_processing SET latest_uid=NULL, validity=NULL, monitored_at=NULL;
UPDATE inbox_mail_analyses SET notified=true WHERE automatic AND NOT notified;

-- These are clocks in their own right. A series can still have future
-- occurrences, so apply the cut at the existing occurrence reader.
UPDATE inbox_message_states
   SET snoozed_until=CASE WHEN snoozed_until>now() THEN snoozed_until END,
       followup_at=CASE WHEN followup_at>now() THEN followup_at END,
       revision=revision+1, updated=now()
 WHERE snoozed_until<=now() OR followup_at<=now();
INSERT INTO service_health(name,seen) VALUES ('server-restored',now())
 ON CONFLICT(name) DO UPDATE SET seen=greatest(service_health.seen,excluded.seen);

-- Both the clock (including lease recovery) and device claims. A new job requires
-- a new generation. No worker has to exist yet on an otherwise new installation.
UPDATE tasks SET state=CASE WHEN state IN ('running','device_running','pause_requested')
                            THEN 'interrupted' ELSE 'failed' END,
       lease_until=NULL, generation=generation+1, revision=revision+1, updated=now(),
       error='Nach dem Zurückholen angehalten. Prüfe vor einem neuen Start, was bereits ausgeführt wurde.'
 WHERE state IN ('queued','waiting_approval','waiting_device','running','device_running','pause_requested');
DELETE FROM outbox;
DO $$ BEGIN
    IF to_regclass('public.procrastinate_jobs') IS NOT NULL THEN
        UPDATE procrastinate_jobs SET status='failed' WHERE status IN ('todo','doing');
    END IF;
    -- Looks already under way are claimed independently of routines.enabled.
    IF EXISTS (SELECT FROM pg_attribute WHERE attrelid='routines'::regclass
               AND attname='check_pending' AND NOT attisdropped) THEN
        UPDATE routines SET check_pending=NULL WHERE check_pending IS NOT NULL;
    END IF;
    -- chat_meetings::begin: nobody is called together again for a time that has passed (as in migration 487).
    IF EXISTS (SELECT FROM pg_attribute WHERE attrelid='chat_meetings'::regclass
               AND attname='begun' AND NOT attisdropped) THEN
        UPDATE chat_meetings SET begun=starts WHERE begun IS NULL AND starts<=now();
    END IF;
END $$;

-- access/routine_jobs, worker/devices and the independent automation runner.
UPDATE routines SET enabled=false, pending='[]', next_run=NULL, revision=revision+1,
       last_event=coalesce((SELECT max(id) FROM events),0)
 WHERE enabled OR pending<>'[]';
UPDATE code_block_triggers SET enabled=false, revision=revision+1 WHERE enabled;
UPDATE code_block_runs SET state='failed',revision=revision+1,updated=now()
 WHERE state IN ('running','waiting_approval');
UPDATE device_schedules SET enabled=false WHERE enabled;
UPDATE desktop_actions SET state='failed' WHERE state IN ('pending','claimed');
UPDATE infrastructure_standing SET resting=now() WHERE revoked IS NULL AND resting IS NULL;
UPDATE infrastructure_incidents SET woken=now() WHERE state='open' AND woken IS NULL;
UPDATE infrastructure_metrics SET next_run=now()+make_interval(mins=>every) WHERE next_run<=now();
DELETE FROM infrastructure_outpost_jobs WHERE state IN ('waiting','taken');

-- Pending permissions must not wake their parents. Preserve history and ownership.
UPDATE acts SET state=CASE WHEN state='proposed' THEN 'declined' ELSE 'uncertain' END
 WHERE state IN ('proposed','executing','undoing');
UPDATE proposals SET state='revoked' WHERE state='pending';
UPDATE assistant_tool_calls SET state='failed',
       decision_state=CASE WHEN decision_state IN ('pending','queued') THEN 'expired' ELSE decision_state END
 WHERE (state='started' OR decision_state IN ('pending','queued'))
   AND NOT (decision_state IS NOT DISTINCT FROM 'queued' AND confirmation->'effect' IS NOT NULL);
UPDATE service_questions SET state='declined' WHERE state='open';
UPDATE service_calls SET state=CASE WHEN state='pending' THEN 'declined' ELSE 'uncertain' END
 WHERE state IN ('pending','executing');
UPDATE infrastructure_proposals SET state=CASE WHEN state='pending' THEN 'declined' ELSE 'uncertain' END
 WHERE state IN ('pending','executing');
UPDATE vault_use_requests SET state=CASE WHEN state='pending' THEN 'declined' ELSE 'uncertain' END
 WHERE state IN ('pending','executing');
UPDATE vault_unlock_requests SET state='expired',ciphertext=NULL WHERE state IN ('pending','approved');
-- Published calendar notices may already exist a day ahead of time.
-- Use the occurrence, not a later digest or the end of quiet hours.
UPDATE notifications SET push_pending=false WHERE push_pending AND NOT coalesce(
    kind='reminder' AND CASE WHEN origin->>'kind'='calendar_event'
      THEN (origin->>'due')::timestamptz>now() ELSE coalesce(source_key,'') NOT LIKE 'inbox:%' AND visible_after>now() END, false);
-- Browser credentials (and their cascading push subscriptions) cannot prove
-- they were still valid at the outage. Paired devices remain in the owner's list.
DELETE FROM sessions WHERE device_id IS NULL;
-- Discard single-use access issued before the outage. Keep permanent recovery codes.
DELETE FROM recovery_codes WHERE expires IS NOT NULL;
UPDATE invitations SET used=true WHERE NOT used;
UPDATE device_pairings SET state='declined' WHERE state='pending';
UPDATE backup_recovery SET revoked=true WHERE NOT revoked;
INSERT INTO notifications(user_id,data_owner,title,body,kind,source_key,attention,push_pending)
SELECT id,ROW(id,NULL)::lumen_data_owner,'Bitte die gekoppelten Geräte prüfen',
       'Es gelten wieder die Passwörter, Wiederherstellungscodes und Geräte vom Zeitpunkt der Sicherung. Entferne Geräte, die keinen Zugang mehr haben sollen.',
       'problem','server-restored:devices',true,false FROM users WHERE active AND admin
ON CONFLICT(user_id,source_key) WHERE source_key IS NOT NULL DO UPDATE SET
   attention=true,push_pending=false,read=false,resolved=false,archived=false,updated=now(),visible_after=now(),snoozed_until=NULL;
-- The snapshot brings the main address of its time back. Only she knows whether it still leads here.
INSERT INTO notifications(user_id,data_owner,title,body,kind,source_key,attention,push_pending)
SELECT id,ROW(id,NULL)::lumen_data_owner,'Bitte die Hauptadresse prüfen',
       'Links und Anmeldungen benutzen wieder die Hauptadresse vom Zeitpunkt der Sicherung. Führt sie nicht mehr zu diesem Server, öffne Einstellungen → Verwaltung → Serveradressen und wähle bei der Adresse, unter der du gerade bist, „Zur Hauptadresse machen“.',
       'problem','server-restored:address',true,false FROM users
 WHERE active AND admin AND EXISTS (SELECT FROM server_addresses WHERE main)
ON CONFLICT(user_id,source_key) WHERE source_key IS NOT NULL DO UPDATE SET
   attention=true,push_pending=false,read=false,resolved=false,archived=false,updated=now(),visible_after=now(),snoozed_until=NULL;
DELETE FROM storage_gc;
COMMIT;
