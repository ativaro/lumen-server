import {useEffect, useState, type ReactNode} from 'react';
import {api} from './api';
import {tr,locale} from './i18n';

type Finding = {kind:string;title:string;evidence:string;next:string;sources:number[]};
type Criterion = {title:string;weight:number};
type Alternative = {title:string;eligibility:string;benefit:string;drawback:string;reasons:string[];scores:(number|null)[];sources:number[]};
type Parameter = {title:string;unit:string;base:number;min:number;max:number;assumption:string;sources:number[]};
export type NotebookContent = {
  findings?:Finding[];criteria?:Criterion[];options?:Alternative[];
  basis?:{source:number;quote:string}[];parameters?:Parameter[];terms?:{coefficient:number;factors:number[]}[];unit?:string;explanation?:string;
};
export type OutputActions = {
  editable:boolean; followup:(text:string)=>void; research:(topic:string)=>void;
  regenerate:()=>void; openTask:(id:string)=>void;
};
type Sources = (indices:number[],quote?:string)=>ReactNode;
type Calculation = {value?:number;scores?:(number|null)[]};
const labels:Record<string,string>={finding:'Erkenntnis',new:'Neu',contradiction:'Widerspruch',review:'Entscheidung prüfen',question:'Rückfrage',research:'Recherche',task:'Aufgabe',milestone:'Meilenstein',reminder:'Erinnerung'};
const numeric=(value:number)=>value.toLocaleString(locale(),{maximumFractionDigits:4,maximumSignificantDigits:9});

export function ReadDialogue({sections,language}:{sections:{heading:string;text:string}[];language:string}){
  const [voices,setVoices]=useState<SpeechSynthesisVoice[]>([]),[active,setActive]=useState(false),[error,setError]=useState('');
  useEffect(()=>{
    const engine=window.speechSynthesis;if(!engine)return;
    const update=()=>setVoices(engine.getVoices().filter(v=>v.localService&&v.lang.toLowerCase().split('-')[0]===language));
    update();engine.addEventListener('voiceschanged',update);
    return()=>{engine.removeEventListener('voiceschanged',update);};
  },[language]);
  useEffect(()=>{
    if(!active)return;
    const engine=window.speechSynthesis;let stop=false;
    function speak(index:number){
      if(stop)return;
      if(index>=sections.length){setActive(false);return;}
      const s=sections[index],utterance=new SpeechSynthesisUtterance(s.heading+'. '+s.text);
      utterance.voice=voices[index%Math.min(2,voices.length)];utterance.lang=language;
      utterance.onend=()=>speak(index+1);
      utterance.onerror=()=>{if(!stop){setActive(false);setError(tr('Die Wiedergabe wurde unterbrochen.'));}};
      engine.speak(utterance);
    }
    speak(0);
    return()=>{stop=true;engine.cancel();};
  },[active,language,sections,voices]);
  return <>{voices.length>0&&<button onClick={()=>{setError('');setActive(!active);}}>{tr(active?'Wiedergabe stoppen':'Dialog vorlesen')}</button>}{error&&<p role="status">{error}</p>}</>;
}

export function Findings({items,format,path,sources,actions,adopted}:{adopted?:(string|null)[];items:Finding[];format:string;path:string;sources:Sources;actions?:OutputActions}){
  return <div className="lpo-findings">{items.map((item,i)=><FindingRow key={i} adopted={adopted?.[i]} {...{item,i,format,path,sources,actions}}/>)}</div>;
}
function FindingRow({item,i,format,path,sources,actions,adopted}:{adopted?:string|null;item:Finding;i:number;format:string;path:string;sources:Sources;actions?:OutputActions}){
  const [when,setWhen]=useState(''),[pending,setPending]=useState(false),[error,setError]=useState('');
  const [taskId,setTaskId]=useState(adopted);
  const id='finding-'+(i+1);
  useEffect(()=>{if(location.hash==='#'+id)document.getElementById(id)?.scrollIntoView({block:'center'});},[id]);
  async function adopt(){
    if(!actions?.editable || pending)return;
    setPending(true);setError('');
    try {
      const reminder=item.kind==='reminder'?new Date(when).toISOString():null;
      const result=await api<{id:string}>(path+'/adopt',{index:i,reminder});
      setTaskId(result.id);
    }catch(e){setError((e as Error).message);}finally{setPending(false);}
  }
  return <section id={id} className="lpo-finding">
    <small>{tr(labels[item.kind]||item.kind)}</small><h3>{item.title}</h3><p>{item.evidence} {sources(item.sources)}</p><p>{item.next}</p>
    {format==='gaps'&&actions&&<div className="lpo-controls"><button disabled={!actions.editable} onClick={()=>actions.followup(item.next)}>{tr('Im Gespräch klären')}</button><button disabled={!actions.editable} onClick={()=>actions.research(item.next)}>{tr('Recherche vorbereiten')}</button></div>}
    {taskId&&actions&&<button onClick={()=>actions.openTask(taskId)}>{tr('Projektaufgabe öffnen')}</button>}
    {format==='action_plan'&&!taskId&&actions?.editable&&<div className="lpo-adopt">
      {item.kind==='reminder'&&<label>{tr('Erinnern am')}<input type="datetime-local" value={when} onChange={e=>setWhen(e.target.value)}/></label>}
      <button disabled={pending||(item.kind==='reminder'&&(!when||new Date(when).getTime()<=Date.now()))} onClick={()=>void adopt()}>{tr(pending?'Wird übernommen …':labels[item.kind]+' übernehmen')}</button></div>}
    {error&&<p role="alert">{error}</p>}
  </section>;
}

export function Calculator({content,path,sources,initial,saved,editable}:{saved?:number[][];editable:boolean;content:NotebookContent;path:string;sources:Sources;initial?:Calculation}){
  const criteria=content.criteria,options=content.options,parameters=content.parameters;
  const defaults=(criteria?.map(c=>c.weight)??parameters?.map(p=>p.base)??[]).map(String);
  const [variants,setVariants]=useState(saved??[]),[saving,setSaving]=useState(false),[saveError,setSaveError]=useState('');
  const [inputs,setInputs]=useState(defaults);
  const variant=variants.findIndex(v=>JSON.stringify(v)===JSON.stringify(inputs.map(Number)));
  async function keep(){
    if(saving)return;
    const values=inputs.map(Number);setSaving(true);setSaveError('');
    try{await api(path+'/check',{values,save:true});setVariants(old=>old.some(v=>JSON.stringify(v)===JSON.stringify(values))?old:[...old,values]);}
    catch(e){setSaveError((e as Error).message);}finally{setSaving(false);}
  }
  const [reply,setReply]=useState<{key:string;data?:Calculation;error?:string}>();
  const key=JSON.stringify(inputs),baseKey=JSON.stringify(defaults);
  const valid=inputs.every((v,i)=>v.trim()!==''&&Number.isFinite(+v)&&+v>=(parameters?.[i]?.min??0)&&+v<=(parameters?.[i]?.max??100));
  useEffect(()=>{
    if(!valid||!inputs.length||(key===baseKey&&initial))return;
    const request=new AbortController();
    const timer=setTimeout(()=>{
      void api<Calculation>(path+'/check',{values:inputs.map(Number)},undefined,request.signal)
        .then(data=>{if(!request.signal.aborted)setReply({key,data});})
        .catch(e=>{if(!request.signal.aborted)setReply({key,error:e.message});});
    },90);
    return()=>{clearTimeout(timer);request.abort();};
  },[key,path,valid,initial,baseKey]);
  function change(i:number,v:string){setInputs(old=>old.map((p,j)=>j===i?v:p));}
  const result=key===baseKey&&initial?initial:reply?.key===key?reply.data:undefined;
  const scores=result?.scores;
  const ranking=(options??[]).map((option,i)=>({option,score:scores?.[i]??null})).sort((a,b)=>(b.score??-1)-(a.score??-1));
  return <section className="lpo-calculator">
    {content.explanation&&<p>{content.explanation}</p>}
    {inputs.length>0&&<>{variants.length>0&&<label>{tr('Gespeicherte Varianten')} <select value={key===baseKey?'base':variant<0?'custom':String(variant)} onChange={e=>setInputs(e.target.value==='base'?defaults:variants[Number(e.target.value)].map(String))}><option value="base">{tr('Ausgangswerte')}</option>{variant<0&&key!==baseKey&&<option value="custom" disabled>{tr('Eigene Einstellung')}</option>}{variants.map((_,i)=><option key={i} value={i}>{tr('Variante')} {i+1}</option>)}</select></label>}<fieldset><legend>{tr(criteria?'Gewichtung':'Annahmen')}</legend>
      {(criteria??parameters??[]).map((c,i)=><div key={i} className="lpo-input-row"><label htmlFor={'measure-'+i}>{c.title}{parameters&&' · '+parameters[i].unit}</label>
        {criteria?<><input id={'measure-'+i} type="range" min="0" max="100" value={inputs[i]} onChange={e=>change(i,e.target.value)}/><output>{inputs[i]}</output></>:
        <><input id={'measure-'+i} type="number" step="any" min={parameters![i].min} max={parameters![i].max} value={inputs[i]} onChange={e=>change(i,e.target.value)}/><small>{numeric(parameters![i].min)} – {numeric(parameters![i].max)} · {parameters![i].assumption} {sources(parameters![i].sources)}</small></>}
      </div>)}</fieldset><button disabled={key===baseKey} onClick={()=>setInputs(defaults)}>{tr('Ausgangswerte')}</button> {editable&&<button disabled={saving||!valid||key===baseKey||variant>=0||!result} onClick={()=>void keep()}>{tr(saving?'Wird gespeichert …':'Variante speichern')}</button>}{saveError&&<p role="alert">{saveError}</p>}
      <div aria-live="polite">{!valid?<p>{tr('Bitte einen Wert innerhalb des angegebenen Bereichs eingeben.')}</p>:reply?.key===key&&reply.error?<p role="alert">{reply.error}</p>:!result?<p>{tr('Wird berechnet …')}</p>:parameters?<p className="lpo-total">{tr('Ergebnis')} <strong>{numeric(result.value!)} {content.unit}</strong></p>:
      <p>{!scores?.some(s=>s!==null)?tr('Keine belastbare Rangfolge mit dieser Gewichtung.'):tr('Höchste Bewertung')+' · '+ranking.filter(r=>r.score===ranking[0].score).map(r=>r.option.title).join(' / ')}</p>}</div></>}
    {parameters&&!!content.terms?.length&&<details><summary>{tr('Rechenweg')}</summary><p>{content.terms.map(t=>[numeric(t.coefficient),...t.factors.map(n=>parameters[n-1].title)].join(' × ')).join(' + ')} = {result?.value===undefined?'…':numeric(result.value)} {content.unit}</p>
    {content.basis?.map((b,i)=><blockquote key={i}>{b.quote} {sources([b.source],b.quote||undefined)}</blockquote>)}
    </details>}
    {ranking.map(({option,score})=><section className="lpo-finding" key={option.title}><h3>{option.title}</h3><p>{score!==null?numeric(score)+' / 10':tr(option.eligibility==='unmet'?'Pflichtanforderung verfehlt':option.eligibility==='unknown'?'Pflichtanforderung offen':'Bewertung offen')}</p><p>{option.benefit}</p><p>{option.drawback} {sources(option.sources)}</p><details><summary>{tr('Warum diese Bewertung?')}</summary><ul>{option.reasons.map((reason,i)=><li key={i}><strong>{criteria![i].title}</strong> · {option.scores[i]??tr('offen')} · {tr('Gewicht')} {inputs[i]}<p>{reason}</p></li>)}</ul></details></section>)}
  </section>;
}
