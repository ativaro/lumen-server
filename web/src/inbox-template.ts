import {api} from './api';
import type {SentencePlan} from './code-sentence-plan';
import {tr, wallTime} from './i18n';

// Translate only a fresh catalog copy. Once saved, the words belong to the person.
export async function inboxTemplate(area:'rule'|'task', id:string) {
  const value = await api<{title:string; policy:string; plan:SentencePlan}>('/inbox/'+area+'-templates?identity='+id);
  value.title = tr(value.title);
  for (const node of value.plan.nodes) {
    const clock = node.kind === 'manual' && JSON.parse(node.config).trigger?.clock;
    node.title = clock?.kind === 'daily' ? tr('Jeden Tag um')+' '+wallTime(clock.time) : tr(node.title);
    if (['ai','ai_check','agent'].includes(node.kind)) node.config = tr(node.config);
  }
  return value;
}
