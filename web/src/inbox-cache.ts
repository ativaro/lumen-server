import type {InboxMessage} from './inbox-mail';

/** One mounted account; never persistent browser storage. */
export class InboxMessageCache{
 private messages=new Map<string,{value:InboxMessage;bytes:number}>();
 private bytes=0;private epoch=0;private running=false;
 private jobs:{background:boolean;execute:()=>Promise<void>}[]=[];
 read(id:string){const row=this.messages.get(id);if(row){this.messages.delete(id);this.messages.set(id,row);}return row?.value;}
 put(value:InboxMessage){
  if(value.body===undefined)return;
  this.remove(value.reference_id);
  const bytes=JSON.stringify(value).length*2;if(bytes>16*1024**2)return;
  this.messages.set(value.reference_id,{value,bytes});this.bytes+=bytes;
  while(this.messages.size>64||this.bytes>16*1024**2){const id=this.messages.keys().next().value!;this.bytes-=this.messages.get(id)!.bytes;this.messages.delete(id);}
 }
 remove(id:string){const old=this.messages.get(id);if(old)this.bytes-=old.bytes;this.messages.delete(id);}
 clear(){this.epoch++;this.messages.clear();this.bytes=0;}
 provider<T>(run:()=>Promise<T>,background=false):Promise<T>{
  const epoch=this.epoch;
  return new Promise<T>((resolve,reject)=>{
   this.jobs.push({background,execute:async()=>{try{if(epoch!==this.epoch)throw new DOMException('Account changed','AbortError');const value=await run();if(epoch!==this.epoch)throw new DOMException('Account changed','AbortError');resolve(value);}catch(e){reject(e);}}});
   void this.drain();
  });
 }
 private async drain(){
  if(this.running)return;this.running=true;
  try{while(this.jobs.length){const first=this.jobs.findIndex(job=>!job.background);await this.jobs.splice(Math.max(0,first),1)[0].execute();}}finally{this.running=false;}
 }
}
