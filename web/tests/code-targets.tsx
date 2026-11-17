import {createRoot} from 'react-dom/client';
import {CodeBuildTargets} from '../src/code-build-targets';
import '../src/style.css';import '../src/appearance.css';import '../src/settings.css';import '@fontsource/dm-sans/latin.css';
if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(location.origin))throw Error('Synthetic fixture only');
const owner='11111111-1111-4111-8111-111111111111';let item:any;
const original=fetch.bind(window);
window.fetch=async(input,init={})=>{
 const url=new URL(String(input),location.origin);if(!url.pathname.startsWith('/api/'))return original(input,init);
 const method=init.method||'GET';
 if(method==='GET')return Response.json({items:item?[item]:[],owners:[{id:owner,name:'Staging-Benutzer',email:'qa@test.invalid'}]});
 const value=JSON.parse(String(init.body));
 if(url.pathname.endsWith('/code-build-targets')&&method==='POST'){item={...value,id:'build-'+'1'.repeat(24),revision:1,enabled:false,public_key:'ssh-ed25519 synthetic-public-key',fingerprint:'SHA256:synthetic'};return Response.json(item);}
 if(url.pathname.endsWith('/check'))return Response.json({report:{ready:true,checks:{system:true,owner:true,private:true},tools:['python3','git'],free_bytes:32*1024**3},target:item});
 if(url.pathname.endsWith('/activate')){item={...item,enabled:true,revision:2};return Response.json({target:item});}
 if(method==='DELETE'){item=null;return Response.json({removed:true});}
 return Response.json({detail:'Unexpected fixture call'},{status:400});
};
createRoot(document.getElementById('root')!).render(<main style={{maxWidth:800,margin:'24px auto',padding:24}}><CodeBuildTargets owner={owner} dirty={()=>{}}/></main>);
