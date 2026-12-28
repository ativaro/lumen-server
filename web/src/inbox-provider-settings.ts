// Provider-owned documentation checked 29 October 2026; discovery for other providers runs on the server.
export type MailServer = {host:string;port:number;protocol:'imap'|'smtp';tls:'ssl'|'starttls'};
export const mailProviders = [
 {id:'bluewin',title:'Bluewin / Swisscom',domains:['bluewin.ch','bluemail.ch'],imap:'imaps.bluewin.ch',smtp:'smtpauths.bluewin.ch',port:465,tls:'ssl',passwordLabel:'E-Mail-Passwort',hint:'Verwende dein Bluewin-E-Mail-Passwort, nicht dein Swisscom-Login.',help:'https://www.swisscom.ch/de/privatkunden/hilfe/e-mail/einrichten.html'},
 {id:'infomaniak',title:'Infomaniak',domains:['ik.me','ikmail.com','etik.com'],imap:'mail.infomaniak.com',smtp:'mail.infomaniak.com',port:587,tls:'starttls',passwordLabel:'E-Mail-Passwort',hint:'Verwende das Passwort deiner E-Mail-Adresse.',help:'https://www.infomaniak.com/en/support/faq/521'},
 {id:'icloud',title:'iCloud',domains:['icloud.com','me.com','mac.com'],imap:'imap.mail.me.com',smtp:'smtp.mail.me.com',port:587,tls:'starttls',passwordLabel:'App-Passwort',hint:'Erstelle bei Apple ein anwendungsspezifisches Passwort für Lumen.',help:'https://support.apple.com/102525'},
] as const;
export function detectedProvider(address:string) {
 const domain=address.trim().split('@');if(domain.length!==2)return '';
 // Google has no preset: it is connected over the person's own service connection.
 if(['gmail.com','googlemail.com'].includes(domain[1].toLowerCase()))return 'google';
 if(['proton.me','protonmail.com','protonmail.ch','pm.me'].includes(domain[1].toLowerCase()))return 'proton';
 if(['outlook.com','outlook.de','hotmail.com','hotmail.de','live.com','live.de','msn.com'].includes(domain[1].toLowerCase()))return 'microsoft';
 return mailProviders.find(p=>(p.domains as readonly string[]).includes(domain[1].toLowerCase()))?.id??'';
}
/** An account of Lumen's former Google sign-in (the server's `moved`): it rests until connected anew. */
export function movedAway(a?:{auth_provider?:string;provider?:string;service_id?:string|null}) {
 return a?.auth_provider==='google'||a?.provider==='google'&&!a.service_id;
}
export function providerServers(id:string):MailServer[] {
 const p=mailProviders.find(p=>p.id===id);return p ? [{host:p.imap,port:993,protocol:'imap',tls:'ssl'},{host:p.smtp,port:p.port,protocol:'smtp',tls:p.tls}] : [];
}
