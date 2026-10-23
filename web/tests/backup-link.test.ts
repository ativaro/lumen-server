import assert from "node:assert/strict";
import { backupEntry } from "../src/backup-link.ts";

const device = "12345678-1234-1234-1234-123456789abc", snapshot = "a".repeat(64);
assert.deepEqual(backupEntry(`?source=${device}&snapshot=${snapshot}&restore_preview=1`), { device, snapshot, preview: true });
assert.equal(backupEntry(`?source=${device}&snapshot=latest&restore_preview=1`), null);
assert.equal(backupEntry(`?source=${device}&snapshot=${snapshot}&source=${device}`), null);
assert.equal(backupEntry(`?source=other-device&snapshot=${snapshot}`), null);
assert.equal(backupEntry(`?source=${device}&snapshot=${snapshot.toUpperCase()}`), null);
assert.equal(backupEntry(`?source=${device}`), null);
assert.equal(backupEntry(`?source=${device}&snapshot=${snapshot}`)?.preview, false);
console.log("Backup selection and non-executing preview links passed.");
