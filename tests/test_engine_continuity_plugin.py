"""The bundled hook only supplements native compaction, never replaces its prompt."""
from pathlib import Path
import json
import shutil
import subprocess

import pytest


def test_compaction_hook_preserves_native_prompt_and_context():
    node = shutil.which('node')
    if not node:
        pytest.skip('Node is required to execute the bundled JavaScript contract')
    asset = Path(__file__).parents[1] / 'server/plugins/lumen-continuity.mjs'
    result = subprocess.run([node, '--input-type=module', '-e', '''
import assert from 'node:assert/strict';
const {LumenContinuity} = await import(process.argv[1]);
const hooks = await LumenContinuity();
assert.deepEqual(Object.keys(hooks), ['experimental.session.compacting']);
for (const id of ['first-session', 'another-session']) {
  const output = {context:['original context'], prompt:'native prompt'};
  await hooks['experimental.session.compacting']({sessionID:id}, output);
  await hooks['experimental.session.compacting']({sessionID:id}, output);
  assert.equal(output.prompt, 'native prompt');
  assert.equal(output.context.length, 2);
  assert.equal(output.context[0], 'original context');
  assert.ok(output.context[1].length < 1600);
  assert.ok(output.context[1].includes('receipt IDs'));
  assert.ok(output.context[1].includes('uncertain outcome'));
  assert.ok(!output.context[1].includes(id));
}
''', asset.as_uri()], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
