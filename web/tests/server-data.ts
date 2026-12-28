// The shared JSON the Rust server serves, as it serves it (rust/src/code_library.rs `capabilities_text`,
// rust/src/inbox_templates.rs `selected`). Fixtures import it instead of files generated beforehand.
import capabilities from '../../server/code_capabilities.json';
import inbox from '../../server/inbox_templates.json';
import {accountDate, accountZone} from '../src/account-zone.ts';

const today = accountDate();
export const codeCapabilities = JSON.parse(JSON.stringify(capabilities)
  .replaceAll('"timezone":""', '"timezone":' + JSON.stringify(accountZone()))
  .replaceAll('"date":"1970-01-01"', `"date":"${today}"`));
export function inboxTemplate(url: URL, area: 'rules' | 'tasks') {
  const identity = url.searchParams.get('identity');
  if (!identity) return inbox[area];
  const value: any = structuredClone((inbox.templates as any)[identity]);
  value.policy = area === 'rules' && url.searchParams.get('mode') === 'tasks' ? 'inbox_tasks' : 'read';
  for (const node of value.plan.nodes) node.id = crypto.randomUUID().replaceAll('-', '');
  const start = JSON.parse(value.plan.nodes[0].config);
  if (['clock', 'calendar'].includes(start.trigger?.kind)) {
    start.trigger.timezone = accountZone();
    if (start.trigger.kind === 'clock') start.trigger.clock.date = today;
    value.plan.nodes[0].config = JSON.stringify(start);
  }
  return value;
}
