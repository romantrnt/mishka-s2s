import assert from 'node:assert/strict';
import {diagnosticCopy as copy} from '../web/clinic/src/DiagnosticCopy.js';
const node=(id,{scope=true,match=true}={})=>({id,closest:()=>scope,matches:()=>match});
for(const [id,value,expected] of [
 ['health','HEALTH —',['Контур: нет данных','Runtime: unknown','运行状态：未知']],
 ['wave-state','WAVE 2/7',['Волна 2/7','Wave 2/7','波动 2/7']],
 ['wave-state','BREATHING ON · 200ms',['Дыхание · Вкл. · 200 мс','Breathing · On · 200 ms','呼吸灯 · 开启 · 200 毫秒']],
 ['wave-state','LIGHTS OFF',['Подсветка выключена','Lights off','灯光关闭']],
 ['production-status','not ready',['Не готов','Not ready','未就绪']],
 ['simulated-status','unavailable',['Недоступен','Unavailable','不可用']],
 ['reader-status','ready',['Готов','Ready','就绪']],
 ['story-playback','inactive',['Не играет','Not playing','未播放']],
 ['degraded-reason','ready',['Проверка допуска','Acceptance check','验收检查']],
 ['state','NONE',['Нет сеанса','No session','无会话']],
 ['','digit',['Цифра','Digit','数字']],
 ['','OFF',['Выкл.','Off','关闭']]
]){
 for(const [i,l] of ['ru','en','zh'].entries())assert.equal(copy(node(id),value,l),expected[i]);
}
assert.equal(copy(node('state'),'some_new_machine_code','ru'),null);
assert.equal(copy(node('state',{scope:false}),'ready','ru'),null);
assert.equal(copy(node('state',{match:false}),'ready','ru'),null);
console.log('39 diagnostic presentation assertions passed; unknown codes and non-diagnostic surfaces untouched.');
