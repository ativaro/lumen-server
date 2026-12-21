// Isolated Vite fixture: actual application, synthetic responses, no server connection.
if (!import.meta.env.DEV || !['127.0.0.1', 'localhost'].includes(location.hostname)) {
  throw Error('UI craft fixture requires the loopback development server');
}
const params = new URLSearchParams(location.search);
const mode = params.get('data') || 'demo';
const worst = mode === 'worst' || mode === 'huge';
const theme = params.get('theme') || 'graphite';
const language = params.get('lang') || 'de';
const reference = params.has('reference');
localStorage.setItem('lumen-language', language);
localStorage.setItem('lumen-appearance', theme);
const now = '2026-11-07T09:00:00Z';
const names = worst ? ['Aleksandra Wiśniewska-Kowalczyk', 'Jo', '👩🏽‍💻 Priya', '王秀英', 'نور الهدى عبد الرحمن'] : ['Anna', 'Jo', 'Sam'];
const titles = reference ? ['Beleuchtung recherchieren', 'VCF Workshop vorbereiten', 'Fotos von der Reise ordnen', 'Notizen zusammenfassen', 'Sicherung überprüfen'] : worst ? [
  'Benachrichtigungseinstellungen für die Zusammenarbeit zwischen Produktentwicklung und Kundendienst',
  'Q3 Board Deck — FINAL (revised) v12 [approved by legal]',
  '王秀英 · Unterlagen für die gemeinsame Planung',
  'نور الهدى عبد الرحمن · Projektübersicht',
  '<script>alert(1)</script> & **Nur Text**',
] : ['Gemeinsam planen', 'Workshop vorbereiten', 'Nächste Schritte'];
const count = reference ? 5 : mode === 'empty' ? 0 : mode === 'one' ? 1 : mode === 'huge' ? 1000 : worst ? 9 : 3;
const description = worst ? 'Für die gemeinsame Planung brauchen wir die aktuellen Unterlagen, eindeutige Zuständigkeiten und eine nachvollziehbare Freigabe. '.repeat(16).slice(0, 2000) : 'Material sammeln, nächste Schritte besprechen und gemeinsam weiterarbeiten.';
const title = i => titles[i % titles.length] + (i >= titles.length ? ' · ' + (i + 1) : '');
const id = i => `00000000-0000-4000-8000-${String(i + 1).padStart(12, '0')}`;
const rows = factory => Array.from({length: count}, (_, i) => factory(i));
const projects = rows(i => ({id: id(i), title: title(i), notes: worst && i === 1 ? '' : description, archived: false, revision: 1, role: i === 2 ? 'reader' : 'owner', updated: now}));
const conversations = rows(i => ({id: 'task-' + i, conversation_id: 'chat-' + i, conversation_title: title(i), title: title(i), kind: 'assistant', state: ['completed', 'failed', 'running'][i % 3], prompt: title(i), result: description, created: now, updated: now, revision: 1, can_write: i !== 2}));
if (reference) {
  for (const row of conversations) row.state = 'completed';
  conversations[0].prompt = 'Ich suche eine gute Beleuchtung für mein Arbeitszimmer. Beziehe bitte die Unterlagen im Projekt mit ein.';
  conversations[0].result = '## Licht dort, wo du es brauchst.\n\nFür deinen Schreibtisch würde ich eine verstellbare Leuchte mit breitem Lichtkegel wählen. Sie ergänzt das Tageslicht, ohne dass du den ganzen Raum heller machen musst.\n\n**Für dein Projekt passen drei Kriterien:** blendfreies Arbeiten, eine dimmbare Lichtquelle und genug Platz neben dem Bildschirm.\n\nIn deinen Unterlagen ist die linke Tischseite frei. Dort kann die Leuchte stehen; das Licht fällt seitlich auf die Arbeitsfläche.';
}
const notes = rows(i => ({id: id(i), title: title(i), body: i === 1 && worst ? '' : '## Nächste Schritte\n\n' + description, kind: 'note', collection: '', revision: 1, created: now, updated: now, can_write: i !== 2, ai_allowed: i !== 2}));
const entries = rows(i => ({id: id(i), kind: ['tool', 'automation', 'code', 'automation'][i % 4], editor: i % 4 === 3 ? 'routine' : null, title: title(i), description: i === 1 && worst ? '' : description, definition: {}, project_id: projects[0]?.id || null, favorite: i === 0, archived: false, revision: 1, last_task: 'task-' + i, task_state: ['completed', 'failed', 'running'][i % 3], routine_enabled: true}));
const files = rows(i => ({id: id(i), family: id(i), name: worst ? ['Q3 Board Deck — FINAL (revised) v12 [approved by legal].pdf', 'IMG_20250914_183022_HDR_portrait_edited_edited.HEIC', 'Vertragsunterlagen_Produktentwicklung_Kundendienst_2026-11-07.pdf'][i % 3] : ['Workshop.pdf', 'Notizen.txt', 'Planung.pdf'][i % 3], mime: 'application/pdf', size: worst && i === 0 ? 12345678901 : i === 1 ? 0 : 1284000, created: now, updated: now, version: i + 1, revision: 1, current: true, folder_id: null, trashed: false, favorite: i === 0, can_write: i !== 2}));
const devices = Array.from({length: count ? worst ? 3 : 1 : 0}, (_, i) => ({id: id(i + 5000), name: worst ? ['ThinkPad Produktentwicklung und Kundendienst · Hauptgerät', 'iPhone von Aleksandra Wiśniewska-Kowalczyk', 'Server für gemeinsame Unterlagen'][i] : 'Mein Laptop', kind: i === 1 ? 'mobile' : 'desktop', can_restore: true, revoked: false, backup_disposition: 'retain', last_backup: now, last_check: i === 1 ? null : now, last_restore: null, backup_state: 'completed', backup_operation: 'backup', backup_error: '', snapshot_count: mode === 'huge' ? 1284 : count, stored_bytes: i === 1 ? null : worst ? 1234567890123 : 1284000000}));
const snapshots = Array.from({length: Math.min(count, 50)}, (_, i) => ({device_id: devices[0]?.id, device_name: devices[0]?.name, snapshot_id: (i + 1).toString(16).padStart(64, '0'), captured_at: now, reporter_name: names[i % names.length], logical_bytes: worst ? 123456789012 : 1284000, files: worst ? 1284000 : 12, checked_at: i === 1 ? null : now, pinned: i === 0, label: worst ? title(i).slice(0, 80) : 'Vor dem Update'}));
const calls = [];
window.__lumenUiCraft = {mode, calls, projects, conversations, notes, entries, files};
const json = (value, status = 200) => new Response(JSON.stringify(value), {status, headers: {'Content-Type': 'application/json'}});
const originalFetch = window.fetch.bind(window);
window.fetch = async (input, options = {}) => {
  const url = new URL(typeof input === 'string' || input instanceof URL ? input : input.url, location.href);
  if (!url.pathname.startsWith('/api/')) {
    if (url.origin !== location.origin && !url.protocol.startsWith('blob')) throw Error('External request blocked by UI fixture');
    return originalFetch(input, options);
  }
  const path = url.pathname.slice(4), method = options.method || (input instanceof Request ? input.method : 'GET');
  calls.push({path, method});
  if (method !== 'GET' && !(method === 'POST' && path === '/note-drafts/tags')) {
    return json({detail: 'UI-Prüfung: Änderungen werden ausschließlich angezeigt und nicht gespeichert.'}, 409);
  }
  if (path === '/me') return json({user: {id: 'ui-craft', name: names[Number(params.get('person') || 0) % names.length], email: worst ? 'bartholomew.fitzgerald@northwind-industries-holdings.example.com' : 'anna@example.test', admin: true, csrf: 'synthetic'}, can_create: true});
  if (path === '/sync-preferences') return json({enabled: false, revision: 1, profile: {language, appearance: theme}});
  if (path === '/health') return json({worker: true});
  if (path === '/system') return json({unavailable: true});
  if (path === '/persona') return json({presets: [], profile: {}});
  if (path === '/events/stream') return new Response(': synthetic\n\n', {headers: {'Content-Type': 'text/event-stream'}});
  if (path === '/notifications' || path === '/notifications/feed') return json({items: [], unread: 0, next: null});
  if (mode === 'loading') await new Promise(resolve => setTimeout(resolve, 60000));
  if (mode === 'error') return json({detail: 'Die Verbindung zum gewählten Dienst ist unterbrochen. Bitte prüfe die Verbindung und versuche es erneut.'}, 503);
  if (path === '/conversations') {
    const page = Number(url.searchParams.get('before') || 0);
    return json({items: conversations.slice(page, page + 5), next: page + 5 < count ? String(page + 5) : null});
  }
  if (path.startsWith('/conversations/')) return json(conversations.find(x => x.conversation_id === path.split('/').pop()) || conversations[0]);
  if (path === '/tasks') return json(conversations);
  if (/^\/tasks\/[^/]+$/.test(path)) return json(conversations.find(x => x.id === path.split('/').pop()) || conversations[0]);
  if (path.endsWith('/tools')) return json([{id: 'step', name: 'lumen_notes_read', label: 'Notiz lesen', state: 'completed', error: null}]);
  if (path.endsWith('/sources')) return json({items: [], unavailable: 0});
  if (path === '/documents') {
    const offset = Number(url.searchParams.get('offset') || 0);
    return json(notes.slice(offset, offset + 100));
  }
  if (path.startsWith('/documents/')) return json(notes.find(x => x.id === path.split('/').pop()) || notes[0]);
  if (path === '/note-drafts/tags') return json({tags: []});
  if (path === '/chats/linked') return json({places: [], chats: [], names: {}});
  if (path === '/drive/browse') {
    const offset = Number(url.searchParams.get('offset') || 0);
    return json({items: files.slice(offset, offset + 100), folders: [], next_offset: offset + 100 < count ? offset + 100 : null, trash_count: 0, matches: []});
  }
  if (path === '/drive/documents/status') return json({enabled: false, states: [], account_budget: 10737418240});
  if (path === '/files-storage') return json({used: worst ? 12345678901 : 1284000, limit: 100000000000, files: count, application: 0});
  if (path === '/project-collections') {
    const offset = Number(url.searchParams.get('offset') || 0);
    return json({items: projects.slice(offset, offset + 50).map(({notes, ...project}) => project), next_offset: offset + 50 < count ? offset + 50 : null});
  }
  if (path.startsWith('/project-collections/')) return json({project: projects.find(p => p.id === path.split('/')[2]) || projects[0], links: [], next_offset: null});
  if (path === '/code-library') {
    const offset = Number(url.searchParams.get('offset') || 0);
    return json({items: entries.slice(offset, offset + 100), next: offset + 100 < count ? offset + 100 : null});
  }
  if (/^\/code-library\/[^/]+$/.test(path)) {
    const entry=entries.find(item=>item.id===path.split('/').pop());
    return entry?json(entry):json({detail:'Eintrag nicht gefunden'},404);
  }
  if (path === '/photos/settings') return json({supported_mimes:['image/jpeg','image/png','image/webp','image/heic','image/heif'],libraries: [{id: 'library', enabled: true, available: true, folder_id: 'photo-folder', revision: 1, can_manage: true}], enabled: true, available: true, can_create: false});
  if (path === '/photos/albums' || path === '/photos/places') return json({items: [], next_cursor: null});
  if (path === '/photos/collections') return json({library: 0, favorites: 0, trash: 0});
  if (path === '/photos') return json({items: [], next_cursor: null, processor_ready: true});
  if (path === '/speech/status' || path === '/voice/status') return json({ready: false});
  if (path === '/vault/storage') return json({ready: true, legacy: 0});
  if (path === '/vault/personal') return json({detail: 'In diesem Testprofil ist noch kein Vault eingerichtet.'}, 404);
  if (path === '/server-updates') return json({available: false, manager: 'helm'});
  if (path === '/backups/overview') return json({devices, months: count ? [{month: '2026-11', count: mode === 'huge' ? 1284 : count}] : [], history: [], quota_per_device: 107374182400, deletion_protected: true});
  if (path === '/backups/devices') return json(devices);
  if (path === '/backups/recovery') return json([]);
  if (path === '/backups/catalogue') return json({items: snapshots, total: mode === 'huge' ? 1284 : count, offset: 0, limit: 50});
  if (/^\/backups\/[^/]+\/usage$/.test(path)) return json({stored_bytes: 1234567890123});
  return json([]);
};
// EventSource is also isolated; importing the real app must never contact a backend.
window.EventSource = class extends EventTarget { close() {} };
const style = document.createElement('style');
style.textContent = '#ui-craft-controls{position:fixed;bottom:6px;left:50%;transform:translateX(-50%);z-index:2147483647;max-width:calc(100vw - 12px);display:flex;flex-wrap:nowrap;white-space:nowrap;overflow-x:auto;gap:2px;padding:4px;background:#d9d9d9;border:1px solid #777;border-radius:8px;color:#111;font:11px/1.25 system-ui}#ui-craft-controls a{display:inline-block;padding:5px 7px;border-radius:5px;color:#111;background:transparent;text-decoration:none;transition:none}#ui-craft-controls a[aria-current]{background:#fff}#ui-craft-controls strong{align-self:center;padding:0 5px;font-size:10px}';
document.head.append(style);
const controls = document.createElement('nav');
controls.id = 'ui-craft-controls';
controls.setAttribute('aria-label', 'UI-Prüfdaten');
const label = document.createElement('strong'); label.textContent = 'Nur Prüfdaten'; controls.append(label);
for (const [value, label] of [['demo', 'Demo data'], ['worst', 'Worst case'], ['empty', 'Leer'], ['one', 'Ein Eintrag'], ['huge', '1.000'], ['error', 'Fehler'], ['loading', 'Laden']]) {
  const link = document.createElement('a');
  const target = new URL(location.href); target.searchParams.set('data', value);
  link.href = target.href; link.textContent = label;
  if (mode === value) link.setAttribute('aria-current', 'true');
  controls.append(link);
}
document.body.append(controls);
if (params.has('states')) {
  const {states} = await import('../src/api');
  Object.keys(states).forEach((state, i) => {
    entries[i] = {...entries[i % entries.length], id: id(i), kind: 'tool', editor: null, title: title(i), last_task: 'task-' + i, task_state: state};
    conversations[i] = {...conversations[i % conversations.length], id: 'task-' + i, conversation_id: 'chat-' + i, state};
  });
}
await import('../src/main.tsx');
