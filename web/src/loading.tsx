import {tr} from './i18n';

export function Loading({label = 'Wird geladen …'}: {label?: string}) {
  return <div className="lumen-loading" role="status" aria-live="polite" aria-label={tr(label)}>
    <span className="lumen-loading-label">{tr(label)}</span>
    <div aria-hidden="true" className="lumen-loading-lines"><span/><span/><span/><span/></div>
  </div>;
}
