import assert from 'node:assert/strict';
import { choiceOf, isAddress, isLoopback, localAddress } from '../src/provider-options.ts';

const cases: [string, string][] = [
  ['192.168.1.20', 'http://192.168.1.20:11434/v1'],
  ['  rechner  ', 'http://rechner:11434/v1'],
  ['rechner:1234', 'http://rechner:1234/v1'],
  ['rechner:80', 'http://rechner:80/v1'],
  ['192.168.1.20/v1', 'http://192.168.1.20:11434/v1'],
  ['http://rechner:1234', 'http://rechner:1234/v1'],
  ['http://rechner:1234/', 'http://rechner:1234/v1'],
  ['https://modell.example', 'https://modell.example/v1'],
  ['[fd00::1]', 'http://[fd00::1]:11434/v1'],
  ['[fd00::1]:8000', 'http://[fd00::1]:8000/v1'],
  // Everything else stays as written; the server answers for it.
  ['http://rechner:1234/v1', 'http://rechner:1234/v1'],
  ['https://modell.example/openai/v1/', 'https://modell.example/openai/v1/'],
  ['ftp://rechner', 'ftp://rechner'],
  ['name:geheim@rechner', 'name:geheim@rechner'],
  ['192.168.1.20 :1', '192.168.1.20 :1'],
  // Typing mistakes are not completed into nonsense.
  ['http//192.168.1.20', 'http//192.168.1.20'],
  ['http:/192.168.1.20', 'http:/192.168.1.20'],
  ['192,168,1,20', '192,168,1,20'],
  ['192.168.1.20:', '192.168.1.20:'],
  ['rechner:99999', 'rechner:99999'],
  ['', ''],
];
for (const [written, address] of cases) assert.equal(localAddress(written), address, written);
assert.equal(choiceOf({ provider: '', base_url: '' }), '');
assert.equal(choiceOf({ provider: 'local', base_url: 'http://rechner:1234/v1' }), 'local');
assert.equal(choiceOf({ provider: 'ollama', base_url: 'https://ollama.com/v1' }), 'ollama');
assert.equal(choiceOf({ provider: 'ollama', base_url: 'http://rechner:11434/v1' }), 'custom');
assert.equal(choiceOf({ provider: 'anthropic', base_url: '' }), 'anthropic');
for (const address of ['http://192.168.1.20:11434/v1', 'https://modell.example/v1', 'http://[fd00::1]:8000/v1', 'http://büro-pc:11434/v1', 'http://DESKTOP_1/v1'])
  assert.ok(isAddress(address), address);
for (const address of ['http//192.168.1.20', '192,168,1,20', 'http://192,168,1,20/v1', 'ftp://rechner', 'name:geheim@rechner', 'http://name:geheim@rechner/v1', '192.168.1.20 :1', 'rechner', ''])
  assert.ok(!isAddress(address), address);
for (const address of ['http://localhost:11434/v1', 'http://LOCALHOST/v1', 'http://127.0.0.1:1/v1', 'http://127.1/v1', 'http://[::1]:8000/v1', 'http://0.0.0.0:8000/v1'])
  assert.ok(isLoopback(address), address);
for (const address of ['http://192.168.1.20/v1', 'http://localhost.example/v1', 'http://[fd00::1]/v1', ''])
  assert.ok(!isLoopback(address), address);
console.log(`${cases.length} completions, choices, addresses and loopback passed`);
