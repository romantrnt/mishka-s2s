import React,{useId} from'react';
import art from '../../../app/foundation/console/key-artwork.json';
// Logical command IDs, not inferred emitter positions or optical feedback.
export const channels={1:[14,15],2:[13,12],3:[10,11],4:[9,8],5:[6,7],6:[3,2,4,5],7:[1,0,17,16]};
export const keyArtwork=art.keys;
export const channelKey=Object.fromEntries(Object.entries(channels).flatMap(([key,ids])=>ids.map(id=>[id,+key])));
export const keyInk=key=>[6].includes(+key)?'#fff':'#181b21';
const state=(lights,id)=>id==null?'unknown':lights?.[id]===0?'off':lights?.[id]===1?'on':'unknown';
function outlineBounds(path){const pairs=[...path.matchAll(/([+-]?\d+(?:\.\d+)?),([+-]?\d+(?:\.\d+)?)/g)].map(m=>[+m[1],+m[2]]),xs=pairs.map(p=>p[0]),ys=pairs.map(p=>p[1]),left=Math.min(...xs),top=Math.min(...ys),w=Math.max(...xs)-left,h=Math.max(...ys)-top;return{x:left+w/2,y:top+h/2,w,h,p:path}}
export function KeyArtwork({keyId,lights,placement,outline,className='',selected=false,activeChannel}) {
 const clip='keycap-'+useId().replace(/[^a-zA-Z0-9_-]/g,''),ref=keyArtwork[keyId], [fill,digit,emblem,comp]=channels[keyId], fillState=state(lights,fill), mark=(kind,id,path)=>path&&<path className={'key-art-mark '+kind} d={path} fillRule="evenodd" data-channel={id} data-state={state(lights,id)} data-on={state(lights,id)==='on'}/>;
 const [x,y,w,h]=ref.bbox, p=placement||outlineBounds(outline);
 const glyphTransform='translate('+(p.x-p.w/2)+' '+(p.y-p.h/2)+') scale('+(p.w/w)+' '+(p.h/h)+') translate('+(-x)+' '+(-y)+')';
 const cap=placement?(p.smooth||p.p):outline;
 return <g className={'key-art '+className} data-key={keyId} data-active={selected} data-fill={fillState} style={{'--key-tone':ref.color,'--key-ink':keyInk(keyId)}}><defs><clipPath id={clip}><path d={cap}/></clipPath></defs><path d={cap} className={'key-art-cap '+(placement?'key-register':'cad-cap')} data-channel={fill} data-state={fillState} data-on={fillState==='on'}/><g clipPath={'url(#'+clip+')'}><g transform={glyphTransform}>{mark('cad-numeral',digit,ref.digit)}{ref.emblem&&mark('cad-glyph',emblem,ref.emblem)}{keyId===7&&<path className="key-backmark" d="M810 650L835 633Q841 629 841 637V644H918Q925 644 925 651Q925 658 918 658H841V665Q841 673 835 669L810 653Q808 651 810 650Z"/>}</g></g>{(selected||activeChannel!=null&&channelKey[activeChannel]===+keyId)&&<path className="art-selection" d={cap}/>} {comp!=null&&<path className="art-comp" d={cap} data-channel={comp} data-state={state(lights,comp)} data-on={state(lights,comp)==='on'} />}</g>
}
