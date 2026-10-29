/** Collapse only a trailing quoted block; keep inline answers and original bytes. */
export function quotedTail(text:string):{main:string;quote:string}{
 const lines=text.match(/[^\n]*\n|[^\n]+$/g)||[];
 let start=text.length,quoted=false;
 for(let i=lines.length-1;i>=0;i--){
  const line=lines[i];
  if(/^\s*$/.test(line)){start-=line.length;continue;}
  if(!/^[ \t]*>/.test(line))break;
  quoted=true;start-=line.length;
 }
 return quoted&&text.slice(0,start).trim()?{main:text.slice(0,start),quote:text.slice(start)}:{main:text,quote:''};
}
