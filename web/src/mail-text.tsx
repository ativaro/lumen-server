import { useLayoutEffect, useRef, useState } from "react";
import { EditorContent, useEditor } from "@tiptap/react";
import StarterKit from "@tiptap/starter-kit";
import { Bold, Italic, Underline, List, ListOrdered, Quote, Link, Undo2, Redo2 } from "lucide-react";
import {api} from "./api";
import type {InboxPreferencesValue} from "./inbox-preferences";
import { tr, useLanguage } from "./i18n";

function paragraphs(text: string) {
  return {type:"doc",content:text.split("\n\n").map(part=>({type:"paragraph",content:part.split("\n").flatMap((line,index)=>[
    ...(index?[{type:"hardBreak"}]:[]),...(line?[{type:"text",text:line}]:[]),
  ])}))};
}

export function MailText({html,text,readOnly,onChange,onReady,children,signature}:{
  html:string|null;text:string;readOnly:boolean;onChange:(value:{body:string;body_html:string})=>void;
  onReady:()=>void;children?:React.ReactNode;signature?:string;
}) {
  const language=useLanguage();
  const [link,setLink]=useState<string|null>(null),[error,setError]=useState(''),[templates,setTemplates]=useState<InboxPreferencesValue['templates']>(undefined);

  const current=useRef({onChange,onReady});current.current={onChange,onReady};
  const emitted=useRef({html,text});
  const editor=useEditor({
    injectCSS:false,extensions:[StarterKit.configure({link:{openOnClick:false}})],
    content:html||paragraphs(text),shouldRerenderOnTransaction:true,
    editorProps:{attributes:{class:"li-mail-rich",role:"textbox","aria-multiline":"true","aria-label":tr("Nachricht")}},
    onCreate(){current.current.onReady();},
    onUpdate({editor}){const value={body:editor.getText({blockSeparator:"\n\n"}),body_html:editor.getHTML()};emitted.current={html:value.body_html,text:value.body};current.current.onChange(value);},
  });
  useLayoutEffect(()=>{if(editor){editor.setEditable(!readOnly,false);editor.view.dom.setAttribute("aria-label",tr("Nachricht"));}},[editor,readOnly,language]);
  useLayoutEffect(()=>{
    if(!editor||(emitted.current.html===html&&emitted.current.text===text))return;
    editor.commands.setContent(html||paragraphs(text),{emitUpdate:false});emitted.current={html,text};
  },[editor,html,text]);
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
    <details className="li-text-insert" onToggle={e=>{if(e.currentTarget.open&&templates===undefined)void api<InboxPreferencesValue>('/inbox/preferences').then(v=>setTemplates(v.templates||[])).catch(e=>setError(e.message));}}><summary>{tr('Text einfügen')}</summary><div>
      <button type="button" disabled={readOnly||!signature} onClick={()=>insert(signature||'')}>{tr('Signatur einfügen')}</button>
      {templates?.length?<select aria-label={tr('Vorlage einfügen')} disabled={readOnly} defaultValue="" onChange={e=>{insert(templates[Number(e.target.value)].body);e.currentTarget.value='';}}><option value="" disabled>{tr('Vorlage einfügen')}</option>{templates.map((item,index)=><option value={index} key={index}>{item.name}</option>)}</select>:<span className="muted">{tr('Vorlagen unter Einstellungen verwalten.')}</span>}
    </div></details>{children}
  </div>
  {link!==null&&<div className="li-link-editor"><label>{tr('Link-Adresse')}<input autoFocus value={link} maxLength={2000} onChange={e=>setLink(e.target.value)} onKeyDown={e=>{if(e.key==='Escape'){setLink(null);editor?.commands.focus();}if(e.key==='Enter'){e.preventDefault();e.currentTarget.parentElement?.parentElement?.querySelector('button')?.click();}}}/></label><button type="button" disabled={readOnly} onClick={()=>{try{if(link){const url=new URL(link);if(!['https:','http:','mailto:'].includes(url.protocol))throw Error();editor?.chain().focus().extendMarkRange('link').setLink({href:link}).run();}else editor?.chain().focus().extendMarkRange('link').unsetLink().run();setError('');setLink(null);}catch{setError(tr('Bitte eine gültige Link-Adresse eingeben.'));}}}>{tr('Übernehmen')}</button><button type="button" onClick={()=>{setLink(null);editor?.commands.focus();}}>{tr('Abbrechen')}</button></div>}
  {error&&<p role="alert" className="error">{error}</p>}
  </>;
}
