import {tr} from './i18n';

// OAuth gives a right a name and no description. Lumen says what the usual words in such a name mean and shows the
// name beside it; where a name says nothing about what may be done, it says that and guesses nothing.
const actions: Record<string, string> = {
  readonly: 'nur lesen', read: 'lesen', write: 'ändern', readwrite: 'lesen und ändern', modify: 'ändern', edit: 'ändern',
  create: 'anlegen', insert: 'hinzufügen', send: 'senden', compose: 'Entwürfe schreiben', delete: 'löschen',
  remove: 'löschen', metadata: 'nur Angaben ohne Inhalt', settings: 'Einstellungen', manage: 'verwalten',
  admin: 'verwalten', full: 'alles', all: 'alles',
};
// The names OpenID Connect defines.
const identity: Record<string, string> = {openid: 'Dich anmelden', email: 'Deine E-Mail-Adresse', profile: 'Dein Name und Profil'};

export function rightName(right: string): string {
  if (identity[right]) return tr(identity[right]);
  let name = right;
  if (/^https?:\/\//.test(right) && URL.canParse(right)) {
    const address = new URL(right);
    name = address.pathname.replace(/^\/+|\/+$/g, '').replace(/^(auth|scopes?)(\/|$)/, '');
    // An address alone narrows nothing down.
    if (!name) return tr('Alles bei {0}').replace('{0}', () => address.host);
  }
  const words = name.replace(/read[-_]only/gi, 'readonly').split(/[.:/_-]+/).filter(Boolean);
  const done = [...new Set(words.flatMap(word => actions[word.toLowerCase()] ? [tr(actions[word.toLowerCase()])] : []))].join(', ');
  const thing = words.filter(word => !actions[word.toLowerCase()]).join(' ');
  return !done ? `${thing || right} (${tr('nicht näher beschrieben')})` : thing ? `${thing}: ${done}` : done;
}
