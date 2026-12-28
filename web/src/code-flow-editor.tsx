import { accountZone } from "./account-zone.ts";
import type {Clock} from "./code-clock-editor";
export type Flow={clock?:Clock;trigger:"interval"|"schedule";minutes:number;cron:string;timezone:string};
export const newFlow=():Flow=>({trigger:"interval",minutes:1440,cron:"0 9 * * *",timezone:accountZone()});
