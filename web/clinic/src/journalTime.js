import {localeNow} from './locale.js';
// One formatter per locale/presentation, not one ICU allocation per message per health tick.
const formatters=new Map();
export function journalTime(at,format='short'){
 const lang=localeNow(),key=lang+':'+format;
 if(!formatters.has(key)){const opts=format==='date'?{day:'numeric',month:'long'}:{hour:'2-digit',minute:'2-digit',hour12:false,...(format==='precise'?{second:'2-digit'}:{})};
  formatters.set(key,new Intl.DateTimeFormat(lang,{...opts,timeZone:'Europe/Moscow'}))}
 return formatters.get(key).format(new Date(at));
}
