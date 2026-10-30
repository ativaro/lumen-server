import {ProviderQueue} from './provider-queue.ts';

/** One mounted user; memory only. Persistent offline copies require separate consent. */
export class CalendarCache<T> extends ProviderQueue{
 private values=new Map<string,{value:T;bytes:number;at:number}>();private bytes=0;
 private pending=new Map<string,Promise<T>>();
 read(key:string){const row=this.values.get(key);if(!row)return;if(Date.now()-row.at>=30000){this.bytes-=row.bytes;this.values.delete(key);return;}this.values.delete(key);this.values.set(key,row);return row.value;}
 find(prefix:string,match:(value:T)=>boolean){for(const key of [...this.values.keys()])if(key.startsWith(prefix)){const value=this.read(key);if(value!==undefined&&match(value))return value;}}
 validate(prefix:string){for(const [key,row] of this.values)if(key.startsWith(prefix))row.at=Date.now();}
 clear(){super.clear();this.values.clear();this.pending.clear();this.bytes=0;}
 load(key:string,read:()=>Promise<T>,remote=false,background=false):Promise<T>{
  const cached=this.read(key);if(cached!==undefined)return Promise.resolve(cached);
  const previous=this.pending.get(key);if(previous)return previous;
  const epoch=this.epoch;
  const result=(remote?this.provider(read,background):Promise.resolve().then(read)).then(value=>{
    if(epoch!==this.epoch)throw new DOMException('Calendar invalidated','AbortError');
    const bytes=JSON.stringify(value).length*2;
    if(bytes<=8*1024**2){const old=this.values.get(key);if(old)this.bytes-=old.bytes;this.values.delete(key);this.values.set(key,{value,bytes,at:Date.now()});this.bytes+=bytes;
      while(this.values.size>12||this.bytes>16*1024**2){const first=this.values.keys().next().value!;this.bytes-=this.values.get(first)!.bytes;this.values.delete(first);}}
    return value;
  }).finally(()=>{if(this.pending.get(key)===result)this.pending.delete(key);});
  this.pending.set(key,result);return result;
 }
 prefetch(key:string,read:()=>Promise<T>,remote=false){if(this.pending.size>=4||this.read(key)!==undefined)return;void this.load(key,read,remote,true).catch(()=>{});}
}
