import { useLayoutEffect, useRef } from "react";
import { EditorContent, useEditor } from "@tiptap/react";
import StarterKit from "@tiptap/starter-kit";
import { Bold, Italic } from "lucide-react";
import { tr, useLanguage } from "./i18n";

function paragraphs(text: string) {
  return {type:"doc",content:text.split("\n\n").map(part=>({type:"paragraph",content:part.split("\n").flatMap((line,index)=>[
    ...(index?[{type:"hardBreak"}]:[]),...(line?[{type:"text",text:line}]:[]),
  ])}))};
}

export function MailText({html,text,readOnly,onChange,onReady,children}:{
  html:string|null;text:string;readOnly:boolean;onChange:(value:{body:string;body_html:string})=>void;
  onReady:()=>void;children?:React.ReactNode;
}) {
  const language=useLanguage();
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
  return <><EditorContent editor={editor}/><div className="li-compose-format" role="group" aria-label={tr("Text formatieren")}>
    <button type="button" aria-label={tr("Fett")} aria-pressed={editor?.isActive("bold")||false} disabled={readOnly||!editor} onMouseDown={e=>e.preventDefault()} onClick={()=>editor?.chain().focus().toggleBold().run()}><Bold size={17}/></button>
    <button type="button" aria-label={tr("Kursiv")} aria-pressed={editor?.isActive("italic")||false} disabled={readOnly||!editor} onMouseDown={e=>e.preventDefault()} onClick={()=>editor?.chain().focus().toggleItalic().run()}><Italic size={17}/></button>{children}
  </div></>;
}
