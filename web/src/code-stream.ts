import { accountFetch } from "./account-request.ts";
import {api,csrf} from './api';
import {tr} from './i18n';
import type {CodeMessage} from './code-chat';

type Listener={snapshot:(messages:CodeMessage[],permissions:any[],questions:any[])=>void;message:(message:CodeMessage)=>void;remove:(id:string)=>void;requests:(permissions:any[],questions:any[])=>void;error:(error:Error|null)=>void};
export async function watchCodeConversation(base:string,session:string,listener:Listener,signal:AbortSignal){
 let generation=0;
 while(!signal.aborted){
  const cycle=++generation, pending=new Map<string,boolean>(),deleted=new Set<string>(),seen=new Set<string>();
  let reader:ReadableStreamDefaultReader<Uint8Array>|undefined;
  const active=()=>!signal.aborted&&cycle===generation;
  async function message(id:string){
   if(!id||deleted.has(id))return;
   if(pending.has(id)){pending.set(id,true);return;}
   pending.set(id,true);
   try{
    while(pending.get(id)&&active()){
     // Read the canonical message: buffered deltas can already be included in the reconnect snapshot.
     await new Promise(resolve=>setTimeout(resolve,40));
     if(!active())break;
     pending.set(id,false);
     const value=await api<CodeMessage>(base+'/engine/session/'+session+'/message/'+encodeURIComponent(id),undefined,undefined,signal);
     if(active()&&!deleted.has(id))listener.message(value);
    }
   }catch(error){if(active())listener.error(error as Error);}
   finally{pending.delete(id);}
  }
  try{
   const response=await accountFetch('/api'+base+'/engine/session/'+session+'/events',{signal,headers:csrf?{'X-Lumen-CSRF':csrf}:{}});
   if(!response.ok)throw Object.assign(Error(tr((await response.json()).detail||'OpenCode-Verbindung fehlgeschlagen.')),{status:response.status});
   if(!response.body)throw Error(tr('Der Browser unterstützt diesen Ereignisstrom nicht.'));
   reader=response.body.getReader();
   const values=await Promise.all([api<CodeMessage[]>(base+'/engine/session/'+session+'/message?limit=50',undefined,undefined,signal),api<any[]>(base+'/engine/permission?session='+session,undefined,undefined,signal),api<any[]>(base+'/engine/question?session='+session,undefined,undefined,signal)]);
   if(!active())break;
   listener.snapshot(...values);listener.error(null);
   let buffer='';const decoder=new TextDecoder();
   while(active()){
    const chunk=await reader.read();if(chunk.done)break;
    buffer+=decoder.decode(chunk.value,{stream:true});
    if(buffer.length>2*1024*1024)throw Error(tr('OpenCode-Ereignis ist zu groß.'));
    let end:number;
    while((end=buffer.indexOf('\n\n'))>=0){
     const frame=buffer.slice(0,end);buffer=buffer.slice(end+2);
     const data=frame.split('\n').filter(line=>line.startsWith('data:')).map(line=>line.slice(5).trimStart()).join('\n');
     if(!data)continue;
     const event=JSON.parse(data),p=event.properties||{};
     if(event.id){if(seen.has(event.id))continue;seen.add(event.id);if(seen.size>2000)seen.delete(seen.values().next().value!);}
     if(p.sessionID!==session)continue;
     if(event.type==='message.removed'){deleted.add(p.messageID);listener.remove(p.messageID);}
     else if(event.type.startsWith('message.'))void message(p.messageID||p.info?.id||p.part?.messageID);
     else if(event.type.startsWith('permission.')||event.type.startsWith('question.')){
      const [permissions,questions]=await Promise.all([api<any[]>(base+'/engine/permission?session='+session,undefined,undefined,signal),api<any[]>(base+'/engine/question?session='+session,undefined,undefined,signal)]);
      if(active())listener.requests(permissions,questions);
     }
    }
   }
  }catch(error){if(!signal.aborted){listener.error(error as Error);if((error as {status?:number}).status===403)return;}}
  finally{generation++;await reader?.cancel().catch(()=>{});}
  if(!signal.aborted)await new Promise<void>(resolve=>{const timer=setTimeout(done,1500);function done(){clearTimeout(timer);signal.removeEventListener('abort',done);resolve();}signal.addEventListener('abort',done,{once:true});});
 }
}
