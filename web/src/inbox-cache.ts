import type {InboxMessage} from './inbox-mail';
import {ProviderQueue} from './provider-queue.ts';

/** One mounted account; never persistent browser storage. */
export class InboxMessageCache extends ProviderQueue{
 private messages=new Map<string,{value:InboxMessage;bytes:number}>();
 private bytes=0;
 has(id:string){return this.messages.has(id);}
 read(id:string){const row=this.messages.get(id);if(row){this.messages.delete(id);this.messages.set(id,row);}return row?.value;}
 put(value:InboxMessage){
  if(value.body===undefined)return;
  this.remove(value.reference_id);
  const bytes=JSON.stringify(value).length*2;if(bytes>16*1024**2)return;
  this.messages.set(value.reference_id,{value,bytes});this.bytes+=bytes;
  while(this.messages.size>64||this.bytes>16*1024**2){const id=this.messages.keys().next().value!;this.bytes-=this.messages.get(id)!.bytes;this.messages.delete(id);}
 }
 remove(id:string){const old=this.messages.get(id);if(old)this.bytes-=old.bytes;this.messages.delete(id);}
 clear(){super.clear();this.messages.clear();this.bytes=0;}
}
