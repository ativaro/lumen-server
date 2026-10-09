import assert from 'node:assert/strict';
import { deflateSync } from 'node:zlib';
import { maskPixels } from '../src/photo-mask-pixels.ts';
const chunk=(type:string,data:Buffer)=>{const size=Buffer.alloc(4);size.writeUInt32BE(data.length);return Buffer.concat([size,Buffer.from(type),data,Buffer.alloc(4)]);};
function fixture(filter:number,bpp=4){
  const w=3,h=2,raw=Buffer.from(bpp===4?[47,123,211,0,9,8,7,128,220,210,200,255,11,22,33,0,44,55,66,128,77,88,99,255]:[47,123,211,9,8,7,220,210,200,11,22,33,44,55,66,77,88,99]);
  const stride=w*bpp,filtered=Buffer.alloc((stride+1)*h);
  for(let y=0;y<h;y++){filtered[y*(stride+1)]=filter;for(let x=0;x<stride;x++){const i=y*stride+x,a=x>=bpp?raw[i-bpp]:0,b=y?raw[i-stride]:0,c=y&&x>=bpp?raw[i-stride-bpp]:0,p=a+b-c,pa=Math.abs(p-a),pb=Math.abs(p-b),pc=Math.abs(p-c);const prediction=filter===0?0:filter===1?a:filter===2?b:filter===3?Math.floor((a+b)/2):pa<=pb&&pa<=pc?a:pb<=pc?b:c;filtered[y*(stride+1)+1+x]=(raw[i]-prediction)&255;}}
  const header=Buffer.alloc(13);header.writeUInt32BE(w);header.writeUInt32BE(h,4);header[8]=8;header[9]=bpp===4?6:2;
  const packed=deflateSync(filtered);
  return Buffer.concat([Buffer.from([137,80,78,71,13,10,26,10]),chunk('IHDR',header),chunk('IDAT',packed.subarray(0,4)),chunk('IDAT',packed.subarray(4)),chunk('IEND',Buffer.alloc(0))]);
}
for(let filter=0;filter<5;filter++){
  const decoded=await maskPixels(fixture(filter));assert.equal(decoded.width,3);assert.equal(decoded.height,2);assert.deepEqual([...decoded.data],[47,123,211,0,9,8,7,128,220,210,200,255,11,22,33,0,44,55,66,128,77,88,99,255]);
  assert.deepEqual([...(await maskPixels(fixture(filter,3))).data.slice(0,4)],[47,123,211,255]);
}
for(const index of [24,28]){const bad=fixture(0);bad[index]=index===24?16:1;await assert.rejects(maskPixels(bad));}
await assert.rejects(maskPixels(fixture(0).subarray(0,50)));
const oversized=fixture(0);oversized.writeUInt32BE(9000000,16);await assert.rejects(maskPixels(oversized));
const badLength=fixture(0);badLength.writeUInt32BE(0xffffffff,33);await assert.rejects(maskPixels(badLength));
console.log('Mask PNG: all five filters, hidden RGB, alpha, split chunks and bounds passed');
