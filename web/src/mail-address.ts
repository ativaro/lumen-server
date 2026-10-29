export function recipientSegment(value:string,caret=value.length){
  let start=0,end=value.length,quoted=false,escaped=false,angle=false;
  for(let i=0;i<value.length;i++){
    const char=value[i];
    if(escaped){escaped=false;continue;}
    if(quoted&&char==='\\'){escaped=true;continue;}
    if(char==='"'){quoted=!quoted;continue;}
    if(!quoted&&char==='<')angle=true;
    if(!quoted&&char==='>')angle=false;
    if(!quoted&&!angle&&',;\n'.includes(char)){if(i<caret)start=i+1;else{end=i;break;}}
  }
  const typed=value.slice(start,Math.min(caret,end)).trim();
  return {start,end,query:(typed.includes('<')?typed.slice(typed.lastIndexOf('<')+1).replace(/>$/,''):typed.replace(/^"|"$/g,'')).slice(0,200)};
}
export function completeRecipient(value:string,caret:number,recipient:{name:string;email:string}){
  const {start,end}=recipientSegment(value,caret),leading=value.slice(start,end).match(/^\s*/)?.[0]||'';
  const name=recipient.name.replace(/[\r\n]/g,' ').trim(),address=name&&name!==recipient.email?'"'+name.replace(/["\\]/g,'\\$&')+'" <'+recipient.email+'>':recipient.email;
  const insert=leading+address+(end===value.length?', ':'');
  return {value:value.slice(0,start)+insert+value.slice(end),caret:start+insert.length};
}

export function recipientParts(value:string){
 const parts:{text:string;email:string;start:number;end:number}[]=[];let offset=0;
 while(offset<value.length){const segment=recipientSegment(value,offset),end=segment.end;if(end===value.length)break;const text=value.slice(offset,end).trim(),email=recipientEmail(text);if(text&&!email)break;if(text)parts.push({text,email,start:offset,end:end+1});offset=end+1;}
 return {parts,offset,tail:value.slice(offset)};
}
export function recipientEmail(text:string){const match=text.trim().match(/^(?:.*<([^<>\s]+@[^<>\s]+)>|([^<>\s,;]+@[^<>\s,;]+))$/);return match?.[1]||match?.[2]||'';}
export function completeGroup(value:string,caret:number,emails:string[]){
 caret=Math.max(recipientParts(value).offset,caret);
 const segment=recipientSegment(value,caret),known=new Set([...recipientParts(value).parts.map(part=>part.email),recipientEmail(value.slice(segment.end))].filter(Boolean).map(email=>email.toLowerCase()));
 const unique=[...new Set(emails.map(email=>email.toLowerCase()))].filter(email=>!known.has(email));
 const insert=unique.join(', ')+(unique.length?', ':'');
 return {value:value.slice(0,segment.start)+insert+value.slice(segment.end),caret:segment.start+insert.length};
}
