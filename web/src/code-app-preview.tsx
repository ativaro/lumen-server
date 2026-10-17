import {useEffect,useRef,useState} from 'react';
import {tr} from './i18n';

type Field={id:string;name:string;type:string;index:number;value:string;checked:boolean;selected:string[]|null};
function valid(value:unknown):value is Field[]{return Array.isArray(value)&&value.length<=200&&JSON.stringify(value).length<=300000&&value.every(v=>v&&typeof v.id==='string'&&typeof v.name==='string'&&typeof v.type==='string'&&!['password','file','hidden'].includes(v.type)&&Number.isInteger(v.index)&&v.index>=0&&v.index<200&&typeof v.value==='string'&&v.value.length<=20000&&typeof v.checked==='boolean'&&(v.selected===null||Array.isArray(v.selected)&&v.selected.every((s:unknown)=>typeof s==='string')));}
export function AppPreview({source,loadUrl,narrow,reset}:{source:string;loadUrl:(channel:string)=>Promise<string>;narrow:boolean;reset:number}){
 const frame=useRef<HTMLIFrameElement>(null),channel=useRef(crypto.randomUUID().replaceAll('-','')),fields=useRef<Field[]>([]),capture=useRef<{id:string;done:()=>void}|null>(null),loader=useRef(loadUrl),previousReset=useRef(reset);
 const [url,setUrl]=useState(''),[error,setError]=useState(''),[ready,setReady]=useState(false);
 loader.current=loadUrl;
 useEffect(()=>{const receive=(e:MessageEvent)=>{if(e.source!==frame.current?.contentWindow||e.data?.lumenApp!==channel.current)return;
  const pending=capture.current;if(e.data.op==='captured'&&pending&&pending.id===e.data.request&&valid(e.data.fields)){fields.current=e.data.fields;pending.done();capture.current=null;}
  if(e.data.op==='ready'){setReady(true);frame.current?.contentWindow?.postMessage({lumenApp:channel.current,op:'restore',fields:fields.current},'*');}
 };window.addEventListener('message',receive);return()=>window.removeEventListener('message',receive);},[]);
 useEffect(()=>{let active=true;void(async()=>{setError('');
  if(previousReset.current!==reset){fields.current=[];previousReset.current=reset;}
  else if(frame.current&&ready){await new Promise<void>(done=>{const id=crypto.randomUUID();capture.current={id,done};frame.current?.contentWindow?.postMessage({lumenApp:channel.current,op:'capture',request:id},'*');setTimeout(()=>{if(capture.current?.id===id){capture.current=null;done();}},500);});}
  if(!active)return;setReady(false);
  if(!source.trim()){setUrl('');return;}
  try{const next=await loader.current(channel.current);if(active)setUrl(next+"&render="+crypto.randomUUID());}catch(e){if(active)setError((e as Error).message);}
 })();return()=>{active=false;};},[source,reset]);
 return <div className={'lc-app-stage'+(narrow?' narrow':'')} aria-busy={!!url&&!ready}>{error&&<p className="error" role="alert">{error}</p>}{url?<iframe ref={frame} title={tr('Lumen App-Vorschau')} src={url} sandbox="allow-scripts allow-forms" referrerPolicy="no-referrer"/>:<p className="muted">{tr('Beschreibe links deine App und erstelle die erste Fassung.')}</p>}</div>;
}
