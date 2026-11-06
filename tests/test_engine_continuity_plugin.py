"""The bundled hook only supplements native compaction, never replaces its prompt."""
from pathlib import Path
import json
import shutil
import subprocess
from types import SimpleNamespace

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


def test_code_runtime_uses_only_bundled_plugin_and_keeps_model_choice(monkeypatch, tmp_path, engine_sdk):
    from server import code_runner
    projects = code_runner.Projects(tmp_path)
    repo = SimpleNamespace(root=tmp_path / 'project', working=tmp_path / 'project/working')
    repo.working.mkdir(parents=True)
    scope = dict(mode='plan', ports=[], connect_ports=[], preview_port=12345)
    monkeypatch.setattr(projects, 'scope', lambda _: scope)
    monkeypatch.setattr(projects, 'allocate_port', lambda: 12346)
    monkeypatch.setattr(projects, 'execution', lambda _: {'available': False})
    monkeypatch.setattr(projects, 'engine_request', lambda *a, **kw: SimpleNamespace(close=lambda: None))
    seen = {}
    def spawn(*args, **kwargs):
        seen.update(json.loads(kwargs['env']['OPENCODE_CONFIG_CONTENT']))
        return SimpleNamespace(poll=lambda: None)
    monkeypatch.setattr(code_runner.subprocess, 'Popen', spawn)
    projects.start(repo, {'model': 'selected-provider/selected-model', 'plugin': ['hostile-project-plugin']}, mode='plan')
    expected = Path(code_runner.__file__).with_name('plugins') / 'lumen-continuity.mjs'
    assert expected.is_file()
    assert seen['plugin'] == [expected.as_uri()]
    assert seen['model'] == 'selected-provider/selected-model'
    assert seen['permission']['external_directory'] == 'deny' and seen['permission']['bash'] == 'deny'
    assert 'COPY server/plugins/lumen-continuity.mjs /runner/plugins/lumen-continuity.mjs' in (
        Path(__file__).parents[1] / 'deploy/Dockerfile.code-runtime').read_text()
