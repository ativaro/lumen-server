import {useEffect,useState} from 'react';
import {createRoot} from 'react-dom/client';
import {AppNavigation,serverApps} from '../src/app-navigation';
import {AppIcon} from '../src/app-icon';
import {LanguageSwitch,useLanguage} from '../src/i18n';
import {Bell,Search,Settings} from 'lucide-react';
import '@fontsource/dm-sans/latin.css';
import '../src/style.css';
import '../src/appearance.css';
import '../src/panorama.css';
function Fixture(){
 useLanguage();const [active,setActive]=useState('code');
 useEffect(()=>{const nav=document.querySelector('.panorama-apps')!;let timer:ReturnType<typeof setTimeout>;const report=()=>{clearTimeout(timer);timer=setTimeout(()=>{const buttons=[...nav.querySelectorAll('button')];parent.postMessage({kind:'navigation-geometry',viewport:innerWidth,visible:buttons.filter(b=>!b.hidden).map(b=>({text:b.textContent,width:b.getBoundingClientRect().width,height:b.getBoundingClientRect().height})),hidden:buttons.filter(b=>b.hidden).map(b=>b.textContent),all:document.querySelectorAll('.app-navigation-popover nav button').length,overflow:document.documentElement.scrollWidth>innerWidth,heading:document.querySelector('h1')?.textContent,contentWidth:document.querySelector('.content')?.getBoundingClientRect().width,focus:document.activeElement?.getAttribute('aria-label')},location.origin);},0);};const observer=new MutationObserver(report);observer.observe(nav,{attributes:true,subtree:true});window.addEventListener('resize',report);void document.fonts.ready.then(report);report();return()=>{observer.disconnect();window.removeEventListener('resize',report);clearTimeout(timer);};},[active]);
 return <div className="panorama" data-page={active}><header className="server-nav"><a className="brand" href="#"><AppIcon name="mark" size={32}/><span>Lumen</span></a><AppNavigation items={serverApps} active={active} select={id=>{setActive(id);return true;}} catalog={()=>{setActive('apps');return true;}}/><div className="nav-tools"><LanguageSwitch/><button aria-label="Benachrichtigungen"><Bell size={18}/></button><button aria-label="Suchen"><Search size={18}/></button><button aria-label="Einstellungen"><Settings size={18}/></button><details className="account-menu"><summary><span className="avatar">QA</span></summary></details></div></header><div className="main"><main className="content"><h1>{serverApps.find(row=>row[0]===active)?.[1]||'Alle Apps'}</h1><label>Theme <select aria-label="Theme" onChange={e=>document.documentElement.dataset.theme=e.target.value}>{['graphite','glass','atelier','midnight'].map(theme=><option key={theme}>{theme}</option>)}</select></label></main></div></div>;
}
createRoot(document.getElementById('root')!).render(<Fixture/>);
