export type DiffLine={text:string;kind:'meta'|'hunk'|'context'|'add'|'remove';old?:number;next?:number};
export type DiffFile={path:string;previous:string;lines:DiffLine[];binary:boolean;renamed:boolean};

function path(value:string){
 if(value.startsWith('"')&&value.endsWith('"')){
  const bytes:number[]=[];
  for(const token of value.slice(1,-1).match(/\\[0-7]{1,3}|\\.|[^\\]/gu)||[]){
   if(/^\\[0-7]/.test(token))bytes.push(parseInt(token.slice(1),8));
   else bytes.push(...new TextEncoder().encode(token.startsWith('\\')?(({n:'\n',r:'\r',t:'\t',b:'\b',f:'\f',v:'\v'} as Record<string,string>)[token[1]]||token[1]):token));
  }
  value=new TextDecoder().decode(new Uint8Array(bytes));
 }
 return value.replace(/^[ab]\//,'');
}

export function parseCodeDiff(text:string):DiffFile[]{
 const files:DiffFile[]=[];let file:DiffFile|undefined,old:number|undefined,next:number|undefined;
 for(const textLine of text.replace(/\n$/,'').split('\n')){
  if(!textLine&&!text)return [];
  if(textLine.startsWith('diff --git ')){
   const header=textLine.slice(11),split=header.lastIndexOf(' b/');
   const names=header.startsWith('a/')&&split>0?[header.slice(0,split),header.slice(split+1)]:header.match(/"(?:\\.|[^"\\])*"|\S+/g)||[];
   file={path:path(names[1]||''),previous:path(names[0]||''),lines:[],binary:false,renamed:false};files.push(file);old=next=undefined;continue;
  }
  if(!file){file={path:'',previous:'',lines:[],binary:false,renamed:false};files.push(file);}
  if((file.path||file.previous)&&old===undefined&&textLine.startsWith('--- ')){file.previous=path(textLine.slice(4));continue;}
  if((file.path||file.previous)&&old===undefined&&textLine.startsWith('+++ ')){const name=path(textLine.slice(4));file.path=name==='/dev/null'?file.previous:name;continue;}
  if(textLine.startsWith('rename from ')){file.previous=path(textLine.slice(12));file.renamed=true;}
  if(textLine.startsWith('rename to ')){file.path=path(textLine.slice(10));file.renamed=true;}
  if(textLine.startsWith('Binary files ')||textLine==='GIT binary patch')file.binary=true;
  const hunk=/^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/.exec(textLine);
  if(hunk){old=Number(hunk[1]);next=Number(hunk[2]);file.lines.push({kind:'hunk',text:textLine});continue;}
  if(old!==undefined&&next!==undefined&&/^[ +\-]/.test(textLine)){
   const kind=textLine[0]==='+'?'add':textLine[0]==='-'?'remove':'context';
   file.lines.push({kind,text:textLine.slice(1),old:kind==='add'?undefined:old++,next:kind==='remove'?undefined:next++});
  }else file.lines.push({kind:'meta',text:textLine});
 }
 return files;
}
