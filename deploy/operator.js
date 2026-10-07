const token = location.hash.slice(1);
window.addEventListener('hashchange', () => { if (location.hash) location.reload(); });
history.replaceState(null, '', '/');
let language = localStorage.getItem('lumen-operator-language') || 'de', translations = {};
const originals = new WeakMap();
function translate() {
 const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
 while (walker.nextNode()) { const node = walker.currentNode; if (node.parentElement.closest('script, #message, #destination, #explanation')) continue;
  if (!originals.has(node)) originals.set(node, node.textContent);
  const original = originals.get(node), key = original.trim();
  node.textContent = language === 'en' && translations[key] ? original.replace(key, translations[key]) : original;
 }
 document.documentElement.lang = language;
 document.querySelector('#explanation').textContent = t(explanations[action.value]);
}
function t(value) { return language === 'en' ? translations[value] || value : value; }
fetch('/operator.en.json').then(r=>r.json()).then(value=>{translations=value; translate();});
document.querySelector('#language').value = language;
document.querySelector('#language').addEventListener('change', event=>{language=event.target.value;localStorage.setItem('lumen-operator-language',language);translate();poll();});
const form = document.querySelector('form'), fields = document.querySelector('fieldset');
const action = document.querySelector('#action'), message = document.querySelector('#message');
const explanations = {
  backup: 'Sichert Datenbank, Schlüssel, Einstellungen, Dateien und empfangene Backups konsistent und verschlüsselt. Laufende Aufträge müssen vorher beendet sein.',
  restore: 'Stellt einen vollständigen Server in einer getrennten Installation wieder her. Prüfe ihn zuerst, bevor du Geräte umstellst.',
  update: 'Prüft das Release, sichert den aktuellen Stand und testet neue Volumes vor dem Umschalten. Alte Daten werden nicht gelöscht.',
  recover: 'Liest den gespeicherten Umschaltpunkt und setzt den passenden Serverstand fort. Bereits neue Schreibdaten werden nicht durch einen blinden Rückfall ersetzt.'
};
function change() {
  for (const section of document.querySelectorAll('[data-when]')) {
    section.hidden = !section.dataset.when.split(' ').includes(action.value);
    for (const input of section.querySelectorAll('input')) input.disabled = section.hidden;
  }
  document.querySelector('#explanation').textContent = t(explanations[action.value]);
  document.querySelector('#confirm').checked = false;
}
action.addEventListener('change', change); change();
async function request(path, body) {
  const response = await fetch(path, {method: body ? 'POST' : 'GET', headers: {Authorization: 'Bearer ' + token, 'Content-Type': 'application/json'}, body: body ? JSON.stringify(body) : undefined});
  const value = await response.json();
  if (!response.ok) throw Error(value.message || 'Zugriff abgelehnt. Öffne den Host-Assistenten erneut.');
  return value;
}
async function poll() {
  try {
    const result = await request('/status');
    fields.disabled = result.state === 'running';
    message.textContent = t(result.message);
    document.querySelector('#destination').textContent = result.state === 'done' && result.destination ? t('Aktives Ziel prüfen: ') + result.destination : '';
  } catch (error) { message.textContent = t(error.message); }
}
form.addEventListener('submit', async event => {
  event.preventDefault();
  const data = Object.fromEntries(new FormData(form));
  data.initialize = data.initialize === 'on';
  fields.disabled = true;
  try {
    await request('/run', data);
    for (const input of form.querySelectorAll('input[type=password]')) input.value = '';
    document.querySelector('#confirm').checked = false;
  } catch (error) { message.textContent = t(error.message); fields.disabled = false; return; }
  await poll();
});
document.querySelector('#release').addEventListener('click', async () => {
  const button = document.querySelector('#release'); button.disabled = true;
  try {
    const release = await request('/release', Object.fromEntries(new FormData(form)));
    form.elements.archive.value = release.archive;
    form.elements.sha256.value = release.sha256;
    message.textContent = t('Signatur geprüft · Version ') + release.revision.slice(0, 12);
  } catch (error) { message.textContent = t(error.message); }
  finally { button.disabled = false; }
});
if (!token) { fields.disabled = true; message.textContent = 'Bitte dieses Fenster über den Host-Assistenten öffnen.'; }
else { poll(); setInterval(poll, 2000); }
