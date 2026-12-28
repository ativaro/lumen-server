import type {MailDraft} from './inbox-composer';
import type {OfflineDraft,OfflineManifest} from './inbox-offline-store';
type Request=<T>(path:string,body?:unknown,method?:string)=>Promise<T>;
export async function syncOfflineDraft(manifest:OfflineManifest,draft:OfflineDraft,request:Request,authenticate:(csrf:string,owner:string)=>void){
 const profile=await request<{user:{id:string;csrf:string}}>('/me');
 if(profile.user.id!==manifest.user)throw Error('Melde Dich mit dem Konto dieser Offlinekopie an. Beide Fassungen bleiben erhalten.');
 authenticate(profile.user.csrf,profile.user.id);
 const accounts=await request<{id:string}[]>('/inbox/accounts');
 if(!accounts.some(account=>account.id===draft.payload.account_id))throw Error('Dieses Mailkonto ist nicht mehr freigegeben. Der lokale Entwurf bleibt erhalten.');
 if(draft.base){const current=await request<MailDraft>('/inbox/drafts/'+draft.payload.id);if(current.state!=='pending'||![draft.base,draft.base+1].includes(current.revision))throw Error('Der Serverentwurf wurde inzwischen verändert. Beide Fassungen bleiben erhalten.');}
 const result=await request<MailDraft>('/inbox/drafts'+(draft.base?'/'+draft.payload.id:''),{...draft.payload,revision:draft.base},draft.base?'PUT':'POST');
 if(result.id!==draft.payload.id||result.account_id!==draft.payload.account_id||result.state!=='pending')throw Error('Der Server hat keinen passenden Entwurf bestätigt. Die lokale Fassung bleibt erhalten.');
 return result;
}
