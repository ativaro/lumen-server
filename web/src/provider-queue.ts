/** Foreground first; an invalidated mounted account cannot publish queued results. */
export class ProviderQueue{
 protected epoch=0;private running=false;
 private jobs:{background:boolean;execute:()=>Promise<void>}[]=[];
 clear(){this.epoch++;}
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
