import {useState} from 'react';
import {Pencil} from 'lucide-react';
import {tr} from './i18n';

export function AudioTranscript({text,change,disabled,label,hasAudio,seek}:{text:string;change:(text:string)=>void;disabled:boolean;label:string;hasAudio:boolean;seek:(seconds:number)=>void}) {
  const [editing,setEditing]=useState(false);
  const marks=Array.from(text.matchAll(/^\[(\d{2}):([0-5]\d)\][ \t]/gm));
  return <div className="audio-transcript-block">
    <div className="audio-transcript-tools"><span>{tr(label)}</span>
      {text&&<button type="button" disabled={disabled} onClick={()=>setEditing(!editing)}><Pencil size={14}/>{tr(editing?'Lesen':'Text bearbeiten')}</button>}</div>
    {!text||editing?<textarea aria-label={tr(label)} value={text} rows={10} maxLength={18000} disabled={disabled}
      placeholder={tr('Füge Text ein oder übernimm das Ergebnis einer Spracherkennung.')} onChange={event=>{setEditing(true);change(event.target.value);}}/>:
      <div className="audio-transcript-reading" aria-label={tr(label)}>
        {marks.length&&marks[0].index===0?marks.map((mark,index)=><div className="audio-transcript-segment" key={mark.index}>
          <button type="button" disabled={!hasAudio} aria-label={tr('Zur Aufnahme springen')+' '+mark[1]+':'+mark[2]} onClick={()=>seek(Number(mark[1])*60+Number(mark[2]))}>{mark[1]}:{mark[2]}</button>
          <p>{text.slice((mark.index??0)+mark[0].length,marks[index+1]?.index??text.length)}</p>
        </div>):<p>{text}</p>}
      </div>}
  </div>;
}
