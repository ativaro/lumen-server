import {useEffect,useLayoutEffect,useRef,useState} from 'react';
import {Check,Pencil} from 'lucide-react';
import {tr} from './i18n';

export type AudioClock={position:number;duration:number;playing:boolean};
/** The longest text of a record, as the server takes it: room for a long meeting or lecture. */
export const RECORD_TEXT=200000;
type Segment={seconds:number;mark:string;speaker:string|null;body:string;tail:string};

// A line starting with "[mm:ss] " opens a Stelle; it runs to the next mark. `tail` keeps the blank lines
// between two Stellen, so correcting one Stelle leaves the rest of the text byte for byte. When the server told
// the speakers apart, "**Name:** " follows the mark (`speaker`; in Notes the name is bold).
const SPEAKER=/^\*\*([^*\n:[\]]{1,60}):\*\* /;
export function audioSegments(text:string):Segment[]|null {
  const marks=Array.from(text.matchAll(/^\[(\d{2,}):([0-5]\d)\][ \t]/gm));
  if(!marks.length||marks[0].index!==0) return null;
  return marks.map((mark,index)=>{
    let rest=text.slice((mark.index??0)+mark[0].length,marks[index+1]?.index??text.length);
    const speaker=SPEAKER.exec(rest)?.[1]??null;if(speaker)rest=rest.slice(speaker.length+6);
    const body=rest.replace(/\s+$/,'');
    return {seconds:Number(mark[1])*60+Number(mark[2]),mark:mark[0],speaker,body,tail:rest.slice(body.length)};
  });
}
export const joinSegments=(segments:Segment[])=>segments.map(segment=>segment.mark+(segment.speaker?'**'+segment.speaker+':** ':'')+segment.body+segment.tail).join('');
/** A name a speaker may get: what fits between "**" and ":**" on one line. */
export const speakerName=(value:string)=>{const name=value.trim();return SPEAKER.test('**'+name+':** ')?name:null;};
/** The speakers of a text in order of their first Stelle, with their Stellen. */
export function audioSpeakers(segments:Segment[]|null) {
  const found=new Map<string,number[]>();
  segments?.forEach((segment,index)=>{if(segment.speaker)found.set(segment.speaker,[...found.get(segment.speaker)??[],index]);});
  return [...found].map(([name,stellen])=>({name,stellen}));
}

function SegmentField({label,value,change,disabled}:{label:string;value:string;change:(value:string)=>void;disabled:boolean}) {
  // The stored Stelle has no trailing blanks; the draft keeps the one just typed until the field is left.
  const field=useRef<HTMLTextAreaElement>(null),[draft,setDraft]=useState<string|null>(null),shown=draft??value;
  // As tall as its text, also after the column changes width.
  useLayoutEffect(()=>{const node=field.current;if(!node)return;
    const fit=()=>{node.style.height='auto';node.style.height=node.scrollHeight+2+'px';},watch=new ResizeObserver(fit);
    fit();watch.observe(node);return()=>watch.disconnect();},[shown]);
  return <textarea ref={field} aria-label={label} rows={1} value={shown} maxLength={RECORD_TEXT} disabled={disabled}
    onChange={event=>{setDraft(event.target.value);change(event.target.value);}} onBlur={()=>setDraft(null)}/>;
}

export function AudioTranscript({text,change,disabled,label,editLabel,hasAudio,seek,clock}:{text:string;change:(text:string)=>void;disabled:boolean;label:string;editLabel:string;hasAudio:boolean;seek:(seconds:number)=>void;clock:AudioClock}) {
  const [editing,setEditing]=useState(false);
  const segments=audioSegments(text),reading=useRef<HTMLDivElement>(null);
  const started=hasAudio&&(clock.playing||clock.position>0);
  const current=started&&segments?segments.reduce((found,segment,index)=>segment.seconds<=clock.position?index:found,-1):-1;
  useEffect(()=>{if(clock.playing&&current>=0)reading.current?.children[current]?.scrollIntoView({block:'nearest'});},[current,clock.playing]);
  function correct(index:number,body:string) {
    // The marks stay as they are; a mark typed into a Stelle would silently split it.
    const clean=body.replace(/^\[(\d{2,}):([0-5]\d)\][ \t]/gm,'').replace(/\s+$/,'');
    change(joinSegments(segments!.map((segment,i)=>i===index?{...segment,body:clean}:segment)));
  }
  const speakers=audioSpeakers(segments).map(speaker=>speaker.name);
  return <div className="audio-transcript-block">
    <div className="audio-transcript-tools"><span>{tr(label)}{segments&&hasAudio&&!editing&&<small>{tr('Klick auf eine Stelle spielt sie ab.')}</small>}</span>
      {text&&<button type="button" disabled={disabled} aria-pressed={editing} onClick={()=>setEditing(!editing)}>{editing?<Check size={14}/>:<Pencil size={14}/>}{tr(editing?'Fertig':editLabel)}</button>}</div>
    {!text||editing&&!segments?<textarea aria-label={tr(label)} value={text} rows={10} maxLength={RECORD_TEXT} disabled={disabled}
      placeholder={tr('Füge Text ein oder übernimm das Ergebnis einer Spracherkennung.')} onChange={event=>{setEditing(true);change(event.target.value);}}/>:
      <div className="audio-transcript-reading" aria-label={tr(label)} ref={reading}>
        {segments?segments.map((segment,index)=>{
          const time=segment.mark.slice(1,segment.mark.indexOf(']')),end=segments[index+1]?.seconds??Math.max(clock.duration,segment.seconds+1);
          // Lumen knows when a Stelle starts, not when each word falls: inside a Stelle the mark advances evenly.
          const words=segment.body.split(/(\s+)/),spoken=index===current?Math.ceil((clock.position-segment.seconds)/Math.max(.1,end-segment.seconds)*words.length):0;
          return <div className={'audio-transcript-segment'+(index===current?' current':'')} key={index}>
            <button type="button" disabled={!hasAudio} aria-label={tr('Abspielen ab')+' '+time} onClick={()=>seek(segment.seconds)}>{time}</button>
            <div>
            {segment.speaker&&(editing&&speakers.length>1?<select className="audio-speaker" aria-label={tr('Stimme der Stelle')+' '+time} value={segment.speaker} disabled={disabled}
                onChange={event=>change(joinSegments(segments.map((other,i)=>i===index?{...other,speaker:event.target.value}:other)))}>{speakers.map(name=><option key={name}>{name}</option>)}</select>:
              <span className="audio-speaker">{segment.speaker}</span>)}
            {editing?<SegmentField label={tr('Stelle')+' '+time} value={segment.body} disabled={disabled} change={value=>correct(index,value)}/>:
              <p className={hasAudio?'playable':''} onClick={()=>{if(hasAudio&&!getSelection()?.toString())seek(segment.seconds);}}>
                {index===current?words.map((word,position)=><span key={position} className={position<spoken?'spoken':''}>{word}</span>):segment.body}</p>}
            </div>
          </div>;
        }):<p>{text}</p>}
      </div>}
  </div>;
}
