import {useEffect,useRef,useState} from 'react';
import {Play,X} from 'lucide-react';
import {tr} from './i18n';
import {audioSegments,audioSpeakers,joinSegments,speakerName} from './audio-transcript';

const unnamed=(name:string)=>/^Stimme \d+$/.test(name);

/** "Stimmen": the speakers Lumen told apart in this recording. Each gets a name here; the name stands in the text
 *  and in every note made from it. Nothing about a voice is kept beyond this recording. */
export function AudioVoices({text,disabled,seek,rename}:{text:string;disabled:boolean;seek:(seconds:number)=>void;rename:(text:string,message:string)=>void}) {
  const segments=audioSegments(text),speakers=audioSpeakers(segments);
  const [open,setOpen]=useState<string|null>(null),[name,setName]=useState(''),[error,setError]=useState('');
  const dialog=useRef<HTMLDialogElement>(null);
  useEffect(()=>{if(!open)return;const opener=document.activeElement,element=dialog.current;element?.showModal();
    return()=>{element?.close();if(opener instanceof HTMLElement&&opener.isConnected)opener.focus();};},[open]);
  if(!segments||speakers.length<2)return null;
  // A voice is heard best where it speaks longest.
  const length=(index:number)=>(segments[index+1]?.seconds??segments[index].seconds+10)-segments[index].seconds;
  const longest=(stellen:number[])=>stellen.reduce((best,index)=>length(index)>length(best)?index:best,stellen[0]);
  const waiting=speakers.filter(speaker=>unnamed(speaker.name)).length;
  const current=speakers.find(speaker=>speaker.name===open);
  function save(){
    if(!current)return;
    const next=speakerName(name);
    if(!next){setError(tr('Bitte einen Namen ohne Sternchen, Doppelpunkt oder eckige Klammern eingeben.'));return;}
    const twin=next!==current.name&&speakers.some(speaker=>speaker.name===next);
    rename(joinSegments(segments!.map(segment=>segment.speaker===current.name?{...segment,speaker:next}:segment)),
      twin?tr('{name} gab es schon. Beide Stimmen sind jetzt eine.').replace('{name}',next)
        :tr('{old} heißt jetzt {name}. Der Name steht in {count} Stellen.').replace('{old}',current.name).replace('{name}',next).replace('{count}',String(current.stellen.length)));
    setOpen(null);
  }
  return <section className="audio-voices" aria-labelledby="audio-voices-title">
    <div className="audio-voices-heading"><h2 id="audio-voices-title">{tr('Stimmen')}</h2>
      <span className="muted">{waiting?tr('Lumen hört {count} Stimmen. Hör je eine Probe und gib ihnen Namen.').replace('{count}',String(speakers.length)):tr('Alle Stimmen haben einen Namen.')}</span></div>
    <ul className="audio-voice-list">{speakers.map(speaker=><li key={speaker.name}>
      <button type="button" className="audio-voice-probe" aria-label={tr('Probe von {name} anhören').replace('{name}',speaker.name)} onClick={()=>seek(segments[longest(speaker.stellen)].seconds)}><Play size={14}/></button>
      <button type="button" className="audio-voice-name" disabled={disabled} onClick={()=>{setName(unnamed(speaker.name)?'':speaker.name);setError('');setOpen(speaker.name);}}>
        <span>{speaker.name}</span><small>{speaker.stellen.length} {tr(speaker.stellen.length===1?'Stelle':'Stellen')} · {tr(unnamed(speaker.name)?'Namen geben':'ändern')}</small></button>
    </li>)}</ul>
    {open&&current&&<dialog ref={dialog} className="audio-note-dialog" aria-labelledby="audio-voice-title" onCancel={event=>{event.preventDefault();setOpen(null);}}>
      <div className="audio-dialog-heading"><h2 id="audio-voice-title">{unnamed(current.name)?tr('Wer ist {name}?').replace('{name}',current.name):current.name}</h2>
        <button aria-label={tr('Schließen')} onClick={()=>setOpen(null)}><X size={18}/></button></div>
      <form onSubmit={event=>{event.preventDefault();save();}}>
        <div className="audio-voice-sample"><button type="button" className="secondary" onClick={()=>seek(segments[longest(current.stellen)].seconds)}><Play size={14}/>{tr('Probe anhören')}</button>
          <p>„{segments[longest(current.stellen)].body}“</p></div>
        <label>{tr('Name')}<input autoFocus value={name} maxLength={60} placeholder={tr('Name tippen')} onChange={event=>{setName(event.target.value);setError('');}}/></label>
        <p className="muted">{tr('Der Name gilt nur in dieser Aufnahme und steht danach im Text. Lumen merkt sich keine Stimme.')}</p>
        {error&&<p role="alert" className="error">{error}</p>}
        <div className="audio-dialog-footer inline-actions"><button type="button" className="secondary" onClick={()=>setOpen(null)}>{tr('Abbrechen')}</button>
          <button className="primary" disabled={!name.trim()}>{tr(unnamed(current.name)?'Zuordnen':'Speichern')}</button></div>
      </form>
    </dialog>}
  </section>;
}
