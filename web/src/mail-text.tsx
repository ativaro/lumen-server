import { useLayoutEffect, useRef, useState, type MutableRefObject } from "react";
import { EditorContent, useEditor } from "@tiptap/react";
import StarterKit from "@tiptap/starter-kit";
import { Bold, Italic, Underline, List, ListOrdered, Quote, Link, Undo2, Redo2 } from "lucide-react";
import {mailImage} from "./mail-image";
import {api} from "./api";
import type {InboxPreferencesValue} from "./inbox-preferences";
import { tr, useLanguage } from "./i18n";

function paragraphs(text: string) {
  return {type:"doc",content:text.split("\n\n").map(part=>({type:"paragraph",content:part.split("\n").flatMap((line,index)=>[
    ...(index?[{type:"hardBreak"}]:[]),...(line?[{type:"text",text:line}]:[]),
  ])}))};
}

export type MailTextHandle={image:(id:string,name:string)=>void;removeImage:(id:string)=>void;link:(url:string,name:string)=>void};

export function MailText({html,text,readOnly,onChange,onReady,children,signature,draft,handle,onFiles,offline=false}:{
  html:string|null;text:string;readOnly:boolean;onChange:(value:{body:string;body_html:string})=>void;
  draft:string;handle:MutableRefObject<MailTextHandle|null>;onFiles:(files:File[],inline:boolean)=>void;
  offline?:boolean;onReady:()=>void;children?:React.ReactNode;signature?:string;
}) {
  const language=useLanguage();
  const [link,setLink]=useState<string|null>(null),[error,setError]=useState(''),[templates,setTemplates]=useState<InboxPreferencesValue['templates']>(undefined);

  const current=useRef({onChange,onReady,onFiles,readOnly});current.current={onChange,onReady,onFiles,readOnly};
  const emitted=useRef({html,text});
  const editor=useEditor({
    injectCSS:false,extensions:[StarterKit.configure({link:{openOnClick:false}}),mailImage(draft,offline)],
    content:html||paragraphs(text),shouldRerenderOnTransaction:true,
    editorProps:{handlePaste:(_view,event)=>{const files=Array.from(event.clipboardData?.files||[]);if(files.length){event.preventDefault();if(!current.current.readOnly)current.current.onFiles(files,true);return true;}return false;},handleDrop:(_view,event)=>{const files=Array.from(event.dataTransfer?.files||[]);if(files.length){event.preventDefault();event.stopPropagation();if(!current.current.readOnly)current.current.onFiles(files,true);return true;}return false;},attributes:{class:"li-mail-rich",role:"textbox","aria-multiline":"true","aria-label":tr("Nachricht")}},
    onCreate(){current.current.onReady();},
    onUpdate({editor}){const value={body:editor.getText({blockSeparator:"\n\n"}),body_html:editor.getHTML()};emitted.current={html:value.body_html,text:value.body};current.current.onChange(value);},
  });
  useLayoutEffect(()=>{if(editor){editor.setEditable(!readOnly,false);editor.view.dom.setAttribute("aria-label",tr("Nachricht"));}},[editor,readOnly,language]);
  useLayoutEffect(()=>{
    if(!editor||(emitted.current.html===html&&emitted.current.text===text))return;
    editor.commands.setContent(html||paragraphs(text),{emitUpdate:false});emitted.current={html,text};
  },[editor,html,text]);
  useLayoutEffect(()=>{handle.current=editor?{image:(id,name)=>{editor.chain().focus().insertContent({type:'mailImage',attrs:{src:'cid:'+id+'@lumen.invalid',alt:name}}).run();},removeImage:id=>{const positions:{pos:number;size:number}[]=[];editor.state.doc.descendants((node,pos)=>{if(node.type.name==='mailImage'&&node.attrs.src==='cid:'+id+'@lumen.invalid')positions.push({pos,size:node.nodeSize});});const tx=editor.state.tr;positions.reverse().forEach(({pos,size})=>tx.delete(pos,pos+size));editor.view.dispatch(tx);},link:(url,name)=>{editor.chain().focus().insertContent({type:'text',text:name,marks:[{type:'link',attrs:{href:url}}]}).run();}}:null;return()=>{handle.current=null;};},[editor,handle]);
  function button(label:string,icon:React.ReactNode,run:()=>void,active:boolean|undefined=undefined,disabled=false){return <button type="button" title={tr(label)} aria-label={tr(label)} aria-pressed={active} disabled={readOnly||!editor||disabled} onMouseDown={e=>e.preventDefault()} onClick={run}>{icon}</button>;}
  function insert(value:string){if(editor)editor.chain().focus().insertContent(paragraphs(value).content).run();}
  return <><EditorContent editor={editor}/><div className="li-compose-format" role="group" aria-label={tr("Text formatieren")}>
    {button('Fett',<Bold size={17}/>,()=>editor?.chain().focus().toggleBold().run(),editor?.isActive('bold'))}
    {button('Kursiv',<Italic size={17}/>,()=>editor?.chain().focus().toggleItalic().run(),editor?.isActive('italic'))}
    {button('Unterstrichen',<Underline size={17}/>,()=>editor?.chain().focus().toggleUnderline().run(),editor?.isActive('underline'))}
    {button('Aufzählung',<List size={17}/>,()=>editor?.chain().focus().toggleBulletList().run(),editor?.isActive('bulletList'))}
    {button('Nummerierte Liste',<ListOrdered size={17}/>,()=>editor?.chain().focus().toggleOrderedList().run(),editor?.isActive('orderedList'))}
    {button('Zitat',<Quote size={17}/>,()=>editor?.chain().focus().toggleBlockquote().run(),editor?.isActive('blockquote'))}
    {button('Link bearbeiten',<Link size={17}/>,()=>setLink(editor?.getAttributes('link').href||''),editor?.isActive('link'))}
    {button('Rückgängig',<Undo2 size={17}/>,()=>editor?.chain().focus().undo().run(),undefined,!editor?.can().undo())}
    {button('Wiederholen',<Redo2 size={17}/>,()=>editor?.chain().focus().redo().run(),undefined,!editor?.can().redo())}
    {!offline&&<details className="li-text-insert" onToggle={e=>{if(e.currentTarget.open&&templates===undefined)void api<InboxPreferencesValue>('/inbox/preferences').then(v=>setTemplates(v.templates||[])).catch(e=>setError(e.message));}}><summary>{tr('Text einfügen')}</summary><div>
      <button type="button" disabled={readOnly||!signature} onClick={()=>insert(signature||'')}>{tr('Signatur einfügen')}</button>
      {templates?.length?<select aria-label={tr('Vorlage einfügen')} disabled={readOnly} defaultValue="" onChange={e=>{insert(templates[Number(e.target.value)].body);e.currentTarget.value='';}}><option value="" disabled>{tr('Vorlage einfügen')}</option>{templates.map((item,index)=><option value={index} key={index}>{item.name}</option>)}</select>:<span className="muted">{tr('Vorlagen unter Einstellungen verwalten.')}</span>}
    </div></details>}{children}
  </div>
  {link!==null&&<div className="li-link-editor"><label>{tr('Link-Adresse')}<input autoFocus value={link} maxLength={2000} onChange={e=>setLink(e.target.value)} onKeyDown={e=>{if(e.key==='Escape'){setLink(null);editor?.commands.focus();}if(e.key==='Enter'){e.preventDefault();e.currentTarget.parentElement?.parentElement?.querySelector('button')?.click();}}}/></label><button type="button" disabled={readOnly} onClick={()=>{try{if(link){const url=new URL(link);if(!['https:','http:','mailto:'].includes(url.protocol))throw Error();editor?.chain().focus().extendMarkRange('link').setLink({href:link}).run();}else editor?.chain().focus().extendMarkRange('link').unsetLink().run();setError('');setLink(null);}catch{setError(tr('Bitte eine gültige Link-Adresse eingeben.'));}}}>{tr('Übernehmen')}</button><button type="button" onClick={()=>{setLink(null);editor?.commands.focus();}}>{tr('Abbrechen')}</button></div>}
  {error&&<p role="alert" className="error">{error}</p>}
  </>;
}
