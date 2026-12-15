import type {Clock} from "./code-clock-editor";
import { tr } from "./i18n";
export type Flow={clock?:Clock;trigger:"interval"|"schedule";minutes:number;cron:string;timezone:string};
export const newFlow=():Flow=>({trigger:"interval",minutes:1440,cron:"0 9 * * *",timezone:Intl.DateTimeFormat().resolvedOptions().timeZone||"Europe/Zurich"});
