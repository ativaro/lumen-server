"""A sandboxed, capability-free form-state relay. Messages never trigger host actions."""
import json
import re
from html import escape
from .code_library_contract import APP_CSP,definition

BOOTSTRAP='''for(const key of ['RTCPeerConnection','webkitRTCPeerConnection','Worker','SharedWorker','WebTransport']){
try{Object.defineProperty(globalThis,key,{value:undefined,writable:false,configurable:false})}catch{}}
'''
INNER='''(()=>{const channel=CHANNEL;let picking=false;
addEventListener('click',e=>{if(!picking)return;picking=false;e.preventDefault();e.stopImmediatePropagation();document.documentElement.style.cursor='';const t=e.target;
if(t instanceof Element)parent.postMessage({lumenApp:channel,op:'picked',target:(t.tagName.toLowerCase()+(t.id?'#'+t.id:'')+' '+(t.textContent||'').trim()).slice(0,500)},'*')},true);
const fields=()=>Array.from(document.querySelectorAll('input,textarea,select')).filter(e=>!['password','file','hidden'].includes(e.type)).slice(0,200);
addEventListener('message',e=>{if(e.source!==parent||e.data?.lumenApp!==channel)return;const d=e.data;
if(d.op==='pick'){picking=true;document.documentElement.style.cursor='crosshair'}
if(d.op==='inspect'||d.op==='check'){if(d.op==='check')restore(d.fields);setTimeout(()=>parent.postMessage({lumenApp:channel,op:'inspected',request:d.request,fields:fields().map((e,i)=>({id:e.id,name:e.name,type:e.type,index:i,value:e.value.slice(0,20000),checked:!!e.checked,selected:e.multiple?Array.from(e.selectedOptions).slice(0,50).map(o=>o.value.slice(0,2000)):null})),text:(document.body?.innerText||'').slice(0,30000)},'*'),200)}
if(d.op==='capture'){const values=fields().map((e,i)=>({id:e.id,name:e.name,type:e.type,index:i,value:e.value.slice(0,20000),checked:!!e.checked,selected:e.multiple?Array.from(e.selectedOptions).map(o=>o.value):null}));
if(JSON.stringify(values).length<=300000)parent.postMessage({lumenApp:channel,op:'captured',request:d.request,fields:values},'*')}
if(d.op==='restore')restore(d.fields);});
function restore(values){if(Array.isArray(values)&&JSON.stringify(values).length<=300000){const all=fields();for(const v of values.slice(0,200)){if(typeof v.value!=='string'||v.value.length>20000)continue;const f=all.find(e=>v.id&&e.id===v.id&&e.type===v.type)||all.find(e=>v.name&&e.name===v.name&&e.type===v.type)||all[v.index];
if(!f||f.type!==v.type||f.id!==v.id||f.name!==v.name)continue;f.value=v.value;f.checked=!!v.checked;if(f.multiple&&Array.isArray(v.selected))for(const o of f.options)o.selected=v.selected.includes(o.value);f.dispatchEvent(new Event('input',{bubbles:true}));f.dispatchEvent(new Event('change',{bubbles:true}))}}} })();'''
OUTER='''(()=>{const channel=CHANNEL,frame=document.querySelector('iframe');
addEventListener('message',e=>{const d=e.data;if(d?.lumenApp!==channel)return;
if(e.source===parent&&['capture','restore','inspect','check','pick'].includes(d.op)&&JSON.stringify(d).length<=310000)frame.contentWindow.postMessage(d,'*');
else if(e.source===frame.contentWindow&&['captured','inspected','picked'].includes(d.op)&&JSON.stringify(d).length<=350000)parent.postMessage(d,'*')});
frame.addEventListener('load',()=>parent.postMessage({lumenApp:channel,op:'ready'},'*'));})();'''


def document(source,channel):
    if not re.fullmatch('[a-f0-9]{32}',channel):raise ValueError('Ungültige Vorschaukennung.')
    definition('app','Lumen App',value={'html':source})
    channel=json.dumps(channel)
    child='<meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="'+escape(APP_CSP,quote=True)+'"><script>'+BOOTSTRAP+INNER.replace('CHANNEL',channel)+'</script>'+source
    return ('<!doctype html><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="'+escape(APP_CSP+'; frame-src about:',quote=True)+'"><title>Lumen App</title>'
        '<style>html,body{margin:0;height:100%}iframe{border:0;width:100%;height:100%}</style>'
        '<iframe title="Lumen App" sandbox="allow-scripts allow-forms" srcdoc="'+escape(child,quote=True)+'"></iframe><script>'+BOOTSTRAP+OUTER.replace('CHANNEL',channel)+'</script>')
