import {useEffect,useImperativeHandle,useRef,useState,type Ref} from 'react';
import {tr} from './i18n';

export type Field={id:string;name:string;type:string;index:number;value:string;checked:boolean;selected:string[]|null};
export type Observation={fields:Field[];text:string};
export type PreviewControls={inspect:(fields?:Field[])=>Promise<Observation>;pick:()=>void};
function valid(value:unknown):value is Field[]{return Array.isArray(value)&&value.length<=200&&JSON.stringify(value).length<=300000&&value.every(v=>v&&typeof v.id==='string'&&typeof v.name==='string'&&typeof v.type==='string'&&!['password','file','hidden'].includes(v.type)&&Number.isInteger(v.index)&&v.index>=0&&v.index<200&&typeof v.value==='string'&&v.value.length<=20000&&typeof v.checked==='boolean'&&(v.selected===null||Array.isArray(v.selected)&&v.selected.every((s:unknown)=>typeof s==='string')));}
export function AppPreview({source,loadUrl,narrow,reset,controls,onPick}:{source:string;loadUrl:(channel:string)=>Promise<string>;narrow:boolean;reset:number;controls?:Ref<PreviewControls>;onPick?:(target:string)=>void}){
 const frame=useRef<HTMLIFrameElement>(null),channel=useRef(crypto.randomUUID().replaceAll('-','')),fields=useRef<Field[]>([]),capture=useRef<{id:string;done:()=>void}|null>(null),loader=useRef(loadUrl),previousReset=useRef(reset);
 const [url,setUrl]=useState(''),[error,setError]=useState(''),[ready,setReady]=useState(false);
 const picked=useRef(onPick);picked.current=onPick;
 const inspection=useRef<{id:string;resolve:(v:Observation)=>void;reject:(e:Error)=>void;timer:ReturnType<typeof setTimeout>}|null>(null);
 function cancelInspection(){const p=inspection.current;if(p){clearTimeout(p.timer);p.reject(new Error(tr('Die Vorschau wurde geändert oder geschlossen. Bitte erneut prüfen.')));inspection.current=null;}}
 useImperativeHandle(controls,()=>({pick(){if(ready)frame.current?.contentWindow?.postMessage({lumenApp:channel.current,op:'pick'},'*');},inspect(values){if(!ready||!frame.current)return Promise.reject(new Error(tr('Bitte warten, bis die App-Vorschau bereit ist.')));cancelInspection();return new Promise((resolve,reject)=>{const id=crypto.randomUUID();const timer=setTimeout(()=>{if(inspection.current?.id===id){inspection.current=null;reject(new Error(tr('Die App hat nicht rechtzeitig geantwortet.')));}},3000);inspection.current={id,resolve,reject,timer};frame.current?.contentWindow?.postMessage({lumenApp:channel.current,op:values?'check':'inspect',fields:values,request:id},'*');});}}),[ready]);
 loader.current=loadUrl;
 useEffect(()=>{const receive=(e:MessageEvent)=>{if(e.source!==frame.current?.contentWindow||e.data?.lumenApp!==channel.current)return;
  if(e.data.op==='picked'&&typeof e.data.target==='string'&&e.data.target.length<=500)picked.current?.(e.data.target);
  const pending=capture.current;if(e.data.op==='captured'&&pending&&pending.id===e.data.request&&valid(e.data.fields)){fields.current=e.data.fields;pending.done();capture.current=null;}
  const p=inspection.current;if(e.data.op==='inspected'&&p&&p.id===e.data.request&&valid(e.data.fields)&&typeof e.data.text==='string'&&e.data.text.length<=30000){clearTimeout(p.timer);inspection.current=null;p.resolve({fields:e.data.fields,text:e.data.text});}
  if(e.data.op==='ready'){setReady(true);frame.current?.contentWindow?.postMessage({lumenApp:channel.current,op:'restore',fields:fields.current},'*');}
 };window.addEventListener('message',receive);return()=>{cancelInspection();window.removeEventListener('message',receive);};},[]);
 useEffect(()=>{let active=true;cancelInspection();void(async()=>{setError('');
  if(previousReset.current!==reset){fields.current=[];previousReset.current=reset;}
  else if(frame.current&&ready){await new Promise<void>(done=>{const id=crypto.randomUUID();capture.current={id,done};frame.current?.contentWindow?.postMessage({lumenApp:channel.current,op:'capture',request:id},'*');setTimeout(()=>{if(capture.current?.id===id){capture.current=null;done();}},500);});}
  if(!active)return;setReady(false);
  if(!source.trim()){setUrl('');return;}
  try{const next=await loader.current(channel.current);if(active)setUrl(next+"&render="+crypto.randomUUID());}catch(e){if(active)setError((e as Error).message);}
 })();return()=>{active=false;};},[source,reset]);
 return <div className={'lc-app-stage'+(narrow?' narrow':'')} aria-busy={!!url&&!ready}>{error&&<p className="error" role="alert">{error}</p>}{url?<iframe ref={frame} title={tr('Lumen App-Vorschau')} src={url} sandbox="allow-scripts allow-forms" referrerPolicy="no-referrer"/>:<p className="muted">{tr('Beschreibe links deine App und erstelle die erste Fassung.')}</p>}</div>;
}
