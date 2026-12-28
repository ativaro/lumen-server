import { accountFetch } from "./account-request.ts";
import { useEffect, useRef, useState } from "react";
import { Pause, Play, Volume2, VolumeX } from "lucide-react";
import { tr } from "./i18n";

// Before the waveform is analysed, and for sound it cannot read, the bars are flat and still show the position.
const flat:number[]=Array(64).fill(0);

export function AudioPlayer({src,seek,onClock}: {src:string;seek:{seconds:number;play?:boolean}|null;onClock:(clock:{position:number;duration:number;playing:boolean})=>void}) {
  const player=useRef<HTMLAudioElement>(null);
  const [duration,setDuration]=useState(0),[position,setPosition]=useState(0),[playing,setPlaying]=useState(false);
  const [peaks,setPeaks]=useState<number[]>([]),[error,setError]=useState(""),[muted,setMuted]=useState(false),[rate,setRate]=useState(1);
  useEffect(()=>{setDuration(0);setPosition(0);setPlaying(false);setPeaks([]);setError("");setMuted(false);setRate(1);},[src]);
  // A chosen Stelle is played, not only reached; a refused start shows the same message as the play button.
  // Only a Stelle chosen while this player is shown: one chosen in the recording opened before starts nothing here.
  const handled=useRef(seek);
  useEffect(()=>{if(!seek||seek===handled.current||!player.current)return;handled.current=seek;player.current.currentTime=Math.min(seek.seconds,duration||seek.seconds);
    // A pause right after the jump interrupts the start; that is no failure.
    if(seek.play!==false)player.current.play().catch(failure=>{if((failure as Error).name!=='AbortError')setError(tr('Die Wiedergabe konnte nicht gestartet werden.'));});},[seek]);
  useEffect(()=>onClock({position,duration,playing}),[position,duration,playing]);
  useEffect(()=>{
    if(!src.startsWith('blob:')||duration<=0||duration>900) return;
    const controller=new AbortController();
    // Analysis is optional and bounded; playback never depends on decoding a waveform.
    void (async()=>{
      try {
        const blob=await (await accountFetch(src,{signal:controller.signal})).blob();
        if(blob.size>32*1024**2) return;
        const context=new OfflineAudioContext(1,1,16000);
        const buffer=await context.decodeAudioData(await blob.arrayBuffer());
        if(controller.signal.aborted||buffer.duration>900) return;
        const samples=buffer.getChannelData(0),bins=64;
        const values=Array.from({length:bins},(_,index)=>{
          const start=Math.floor(index*samples.length/bins),end=Math.floor((index+1)*samples.length/bins);
          let peak=0;
          for(let i=start;i<end;i+=Math.max(1,Math.floor((end-start)/512))) peak=Math.max(peak,Math.abs(samples[i]));
          return peak;
        });
        const maximum=Math.max(...values,.001);
        setPeaks(values.map(value=>value/maximum));
      } catch { /* Unsupported waveform formats retain normal playback. */ }
    })();
    return ()=>controller.abort();
  },[src,duration]);
  const time=(value:number)=>Math.floor(value/60)+':'+String(Math.floor(value%60)).padStart(2,'0');
  async function play() {
    try { if(playing) player.current?.pause();else await player.current?.play(); }
    catch {setError(tr('Die Wiedergabe konnte nicht gestartet werden.'));}
  }
  return <div className="audio-player">
    <audio key={src} ref={player} src={src} preload="metadata" className="audio-native" aria-label={tr('Aufnahme abspielen')}
      onLoadedMetadata={event=>{const value=event.currentTarget.duration;if(Number.isFinite(value))setDuration(value);}}
      onTimeUpdate={event=>setPosition(event.currentTarget.currentTime)} onPlay={()=>setPlaying(true)}
      onPause={()=>setPlaying(false)} onEnded={()=>setPlaying(false)}
      onError={()=>setError(tr('Die Aufnahme konnte nicht geladen werden.'))}/>
    <div className="audio-transport">
      <button type="button" className="primary audio-play" onClick={play} aria-label={tr(playing?'Wiedergabe pausieren':'Wiedergabe starten')}>{playing?<Pause size={18}/>:<Play size={18}/>}</button>
      {/* The waveform shows the position; the range input on top of it is the way to move it, by pointer and by keyboard. */}
      <div className="audio-seek">
        <div className="audio-waveform" role="img" aria-label={tr(peaks.length?'Wellenform der Aufnahme':'Audiovorschau')}>
          {(peaks.length?peaks:flat).map((value,index)=><span key={index} className={index/64<position/(duration||1)?'played':''} style={{height:Math.max(3,value*40)+'px'}}/>)}
        </div>
        <input type="range" aria-label={tr('Position in der Aufnahme')} min={0} max={duration||1} step={.1} value={position}
          onChange={event=>{if(player.current)player.current.currentTime=Number(event.target.value);setPosition(Number(event.target.value));}}/>
      </div>
      <span>{time(position)} / {time(duration)}</span>
      <select aria-label={tr('Abspielgeschwindigkeit')} value={rate} onChange={event=>{const next=Number(event.target.value);setRate(next);if(player.current)player.current.playbackRate=next;}}>
        {[.75,1,1.25,1.5,2].map(value=><option value={value} key={value}>{value}×</option>)}
      </select>
      <button type="button" className="audio-mute" aria-label={tr('Ton umschalten')} aria-pressed={muted} onClick={()=>{setMuted(!muted);if(player.current)player.current.muted=!muted;}}>{muted?<VolumeX size={17}/>:<Volume2 size={17}/>}</button>
    </div>
    {error&&<p role="alert" className="error">{error}</p>}
  </div>;
}
