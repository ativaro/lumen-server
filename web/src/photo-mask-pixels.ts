// Read only Lumen-generated non-interlaced 8-bit RGB(A) PNGs. Canvas decoding
// discards RGB under zero alpha, which must remain available to the restore brush.
export async function maskPixels(bytes:Uint8Array):Promise<{width:number;height:number;data:Uint8ClampedArray}> {
  const fail=()=>{throw new Error('Unsupported or damaged mask PNG');};
  if(bytes.length>64*1024**2||bytes.length<45||!bytes.subarray(0,8).every((v,i)=>v===[137,80,78,71,13,10,26,10][i]))fail();
  const view=new DataView(bytes.buffer,bytes.byteOffset,bytes.byteLength);
  let width=0,height=0,bpp=0,end=false;const chunks:Uint8Array<ArrayBuffer>[]=[];
  for(let offset=8;offset+12<=bytes.length;){
    const size=view.getUint32(offset),type=String.fromCharCode(...bytes.subarray(offset+4,offset+8));
    if(size>bytes.length-offset-12)fail();
    if(type==='IHDR'){
      if(offset!==8||size!==13)fail();width=view.getUint32(offset+8);height=view.getUint32(offset+12);
      bpp=bytes[offset+17]===6?4:bytes[offset+17]===2?3:0;
      if(!width||!height||width*height>8000000||bytes[offset+16]!==8||!bpp||bytes[offset+18]!==0||bytes[offset+19]!==0||bytes[offset+20]!==0)fail();
    } else if(type==='IDAT'){if(!bpp)fail();chunks.push(bytes.slice(offset+8,offset+8+size));}
    else if(type==='IEND'){if(size!==0||offset+12!==bytes.length)fail();end=true;break;}
    offset+=size+12;
  }
  if(!end||!chunks.length)fail();
  const stride=width*bpp,expected=(stride+1)*height,filtered=new Uint8Array(expected);
  const reader=new Blob(chunks).stream().pipeThrough(new DecompressionStream('deflate')).getReader();
  let offset=0;
  try{for(;;){const {done,value}=await reader.read();if(done)break;if(offset+value.length>expected)fail();filtered.set(value,offset);offset+=value.length;}}finally{await reader.cancel();}
  if(offset!==expected)fail();
  const raw=new Uint8Array(stride*height),data=new Uint8ClampedArray(width*height*4);
  for(let y=0;y<height;y++){
    const filter=filtered[y*(stride+1)];if(filter>4)fail();
    for(let x=0;x<stride;x++){
      const i=y*stride+x,a=x>=bpp?raw[i-bpp]:0,b=y?raw[i-stride]:0,c=y&&x>=bpp?raw[i-stride-bpp]:0;
      const p=a+b-c,pa=Math.abs(p-a),pb=Math.abs(p-b),pc=Math.abs(p-c);
      const prediction=filter===0?0:filter===1?a:filter===2?b:filter===3?Math.floor((a+b)/2):pa<=pb&&pa<=pc?a:pb<=pc?b:c;
      raw[i]=(filtered[y*(stride+1)+1+x]+prediction)&255;
    }
  }
  for(let i=0,j=0;i<raw.length;i+=bpp,j+=4){data[j]=raw[i];data[j+1]=raw[i+1];data[j+2]=raw[i+2];data[j+3]=bpp===4?raw[i+3]:255;}
  return {width,height,data};
}
