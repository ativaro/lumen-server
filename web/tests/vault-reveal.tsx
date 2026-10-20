import '@fontsource/dm-sans/latin.css';
import '../src/style.css';
import '../src/appearance.css';
import '../src/vault.css';
import {StrictMode, useState} from 'react';
import {createRoot} from 'react-dom/client';
import {VaultEntry} from '../src/vault-entry';
import type {VaultWorker} from '../src/vault-client';

// Generated synthetic values stay inside this fixture and never enter test results.
const values = Object.fromEntries(['a', 'b'].map(id => [id, {
  Title: 'Eintrag ' + id.toUpperCase(), Password: crypto.randomUUID(), Zusatzcode: crypto.randomUUID(),
  LumenType: 'login', LumenCollection: '', UserName: '', URL: '', Notes: '',
}])) as Record<string, Record<string, string>>;
let held: (() => void) | null = null, defer = false, copies = 0, saves = 0, savedDraft = false, draft = '';
const worker = {async call(method: string, id: string, key?: string | boolean) {
  if (method === 'get') return {fields: {...values[id], ...(!key ? {Password: '••••••••••••', Zusatzcode: '••••••••••••'} : {})}, history: 0, modified: ''};
  if (method !== 'field' || typeof key !== 'string') throw Error('Unexpected synthetic operation');
  if (defer) {defer = false; await new Promise<void>(resolve => {held = resolve;});}
  return values[id][key];
}} as VaultWorker;
Object.defineProperty(navigator, 'clipboard', {configurable: true, value: {
  async writeText() { copies++; },
}});
function Fixture() {
  const [id, setId] = useState('a'), [revision, setRevision] = useState(0), [visible, setVisible] = useState(true);
  const input = () => document.querySelector<HTMLInputElement>('input[aria-label="Passwort / Token"]')!;
  Object.assign(window, {vaultRevealFixture: {
    select: (next: string) => setId(next), rekey: () => setRevision(n => n + 1),
    lock: () => setVisible(false), unlock: () => setVisible(true),
    defer: () => {defer = true;}, release: () => {held?.(); held = null;}, pending: () => !!held,
    matches: () => input().value === values[id].Password,
    masked: () => input().value === '••••••••••••',
    draft: () => {
      draft = crypto.randomUUID();
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(input(), draft);
      input().dispatchEvent(new Event('input', {bubbles: true}));
    },
    hasDraft: () => input().value === draft,
    results: () => ({copies, saves, savedDraft}),
  }});
  return <main style={{maxWidth: 900, padding: 24, margin: 'auto'}}><h1>Lumen Vault</h1>{visible &&
    <VaultEntry key={id + ':' + revision} id={id} worker={worker} writable busy={false}
      dirty={() => {}} flag={async () => {}} save={async (_id, fields) => {saves++; savedDraft = fields.Password === draft;}}/>}</main>;
}
createRoot(document.getElementById('root')!).render(<StrictMode><Fixture/></StrictMode>);
