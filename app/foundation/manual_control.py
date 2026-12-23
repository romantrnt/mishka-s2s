"""Opt-in local operator owner. Never installed on a deployed stand by a preview build.

The real UART is only the sink; the scene engine stays alive while individual targets
are borrowed. A rig clear, fault or USB replacement wins. No firmware/optical ACK.
"""
import asyncio
from collections import OrderedDict
import json
import os
import secrets
import unicodedata
import uuid

from fastapi import Request
from fastapi.responses import JSONResponse

from .lighting import LightingCommand
from .runtime_settings_control import _origin, _unique_object
from .validation import MockMiniLLMValidator
from .s2s import InputNormalizer

def targets(sink):
    raw = sink.snapshot()
    return [int(raw[str(i)]) for i in range(18)]

class Overlay:
    def __init__(self, sink, current):
        self.sink, self.current = sink, current
        self.scene, self.borrow = targets(sink), {}
    def __getattr__(self, key):
        return getattr(self.sink, key)
    def set_element(self, element_id, state, transition_ms=0):
        self.set_elements([LightingCommand(element_id,state,transition_ms)])
    def set_elements(self, commands):
        actual = []
        if not self.current():
            self.borrow.clear()
        for c in commands:
            self.scene[c.element_id] = c.state
            if c.element_id not in self.borrow:
                actual.append(c)
        if actual:
            self.sink.set_elements(actual)
    def manual(self, changes):
        if not self.current():
            raise ValueError("state_changed")
        batch=[LightingCommand(i,n,0,False) for i,n in changes.items()]
        self.sink.set_elements(batch)
        self.borrow.update(changes)
    def release(self):
        old=list(self.borrow)
        self.borrow.clear()
        if old and self.current():
            self.sink.set_elements([LightingCommand(i,self.scene[i],0,False) for i in old])
    def clear_all(self, transition_ms=0):
        self.borrow.clear()
        self.scene=[0]*18
        self.sink.clear_all(transition_ms)

class Refusal(Exception):
    def __init__(self,status,reason): self.status,self.reason=status,reason

class ManualOwner:
    def __init__(self,stand,enabled=None):
        self.stand=stand; self.enabled=os.getenv("MISHKA_MANUAL_CONTROLS")=="1" if enabled is None else enabled
        self.csrf=secrets.token_urlsafe(32); self.ticket=""; self.key=None; self.rev=0
        self.rates=[];self.cache=OrderedDict(); self.overlay=None; self.lease=None; self.worker=None
        self.phase=""; self.busy=False; self.lock=asyncio.Lock()
    def context(self):
        s=self.stand; a=s.application; sid=s.active_session_id
        node=a.canonical_runtime.sessions.get(sid); record=a.sessions.get(sid)
        engine=a.bounded_s2s; output=getattr(s,"lighting_output",None)
        key=(sid,id(record),a._session_epochs.get(sid),getattr(s,'_hid_generation',0),
             getattr(s,'_lighting_fault_generation',0),id(output),id(getattr(a,'_journal_visits',{}).get(sid)))
        return key,sid,node,record,engine,output
    def allowed(self,c):
        _,_,node,record,_,out=c
        return bool(self.enabled and out and node and record and
                    not getattr(self.stand,'_closed',True) and node.mode not in {
                     "safety_stop","support_intake","wellbeing_check","complaint_intake","session_closed"}
                    and not getattr(node,"support_alert_kind",None) and not getattr(node,"safety_stop",False)
                    and not getattr(node,"non_critical_alert_kind",None)
                    and getattr(node,"safety_severity", "none") == "none"
                    and self.stand.physical_hardware_ready())
    def voice_allowed(self,c):
        _,sid,node,record,e,_=c
        v=getattr(e,'response_validator',None)
        return bool(self.allowed(c) and node.mode=="bear_dialogue" and node.handset=="up" and node.audio_open
           and record.handset_up and getattr(node, "interaction_open", True)
           and not getattr(node, "pending_initiative", None)
           and not getattr(node, "pending_game_offer", None)
           and not getattr(node, "dialogue_information_kind", None)
           and not node.active_audio_id and not node.playback_lease
           and not self.stand.application._active_audio.get(sid)
           and v and v.enable_regex and v.enable_llm and v.fail_closed and v.mini
           and not isinstance(v.mini,MockMiniLLMValidator))
    def detach(self,restore):
        p=self.overlay
        if self.lease: self.lease.cancel(); self.lease=None
        if not p:return
        led=self.stand.application.led
        try:
            if restore and led.output is p and led.exhibition_effects.output is p:p.release()
        finally:
            if led.output is p:led.output=p.sink
            if led.exhibition_effects.output is p:led.exhibition_effects.output=p.sink
            self.overlay=None
    def scope(self):
        c=self.context()
        if c[0]!=self.key:
            self.detach(False)
            if self.worker and not self.worker.done():self.worker.cancel()
            self.rates=[]; self.phase=""; self.ticket=secrets.token_urlsafe(12); self.rev+=1
            self.cache.clear(); self.key=c[0]
        return c
    def snapshot(self):
        c=self.scope(); allowed=self.allowed(c)
        if not allowed and self.overlay: self.detach(False)
        try:
            vals=targets(c[5]) if c[5] is not None and self.stand.physical_hardware_ready() else None
        except (ValueError,TypeError,KeyError,AttributeError,OSError): vals=None;allowed=False
        return dict(online=vals is not None,writable=allowed,speech=allowed and self.voice_allowed(c),
          channels=vals,handset=getattr(c[2],'handset','unknown') if vals is not None else 'unknown',
          visit=self.ticket,revision=str(self.rev),csrf=self.csrf,
          manual=bool(self.overlay and self.overlay.borrow),phase=self.phase,
          reason='' if allowed else 'Управление недоступно')
    def light(self,c,action,b):
        if action=='release':
            self.detach(True); return
        led=self.stand.application.led; actual=c[5]; k=c[0]
        if self.overlay is None:
            if led.output is not actual or led.exhibition_effects.output is not actual:raise Refusal(409,"lighting_owner")
            def current():
                n=self.context()
                return n[0]==k and self.allowed(n) and self.stand.application.led.output is self.overlay and self.overlay is not None
            self.overlay=Overlay(actual,current); led.output=led.exhibition_effects.output=self.overlay
        elif led.output is not self.overlay or led.exhibition_effects.output is not self.overlay:
            self.detach(False); raise Refusal(409,"lighting_owner")
        self.overlay.manual(dict.fromkeys(range(18),0) if action=='blackout' else {b['channel']:int(b['on'])})
        if self.lease:self.lease.cancel()
        def expire():
            self.detach(True);self.rev+=1
        self.lease=asyncio.get_running_loop().call_later(30,expire)
    async def speak(self,c,text):
        if not self.voice_allowed(c):raise Refusal(409,'voice_unavailable')
        s=self.stand; a=s.application; sid=c[1];engine=c[4]; key=c[0]
        guard=s._audio_owner_guard(sid,physical=True)
        initial_scope=engine._capture_cancel_scope(sid)
        text=InputNormalizer().normalize(text)
        if (not text or len(text)>280 or InputNormalizer().normalize(text)!=text
                or any(unicodedata.category(x).startswith("C") or x in "<>" for x in text)):
            raise Refusal(422,"invalid_text")
        def current():
            n=self.context()
            return n[0]==key and self.voice_allowed(n) and guard()
        try:
            decision=await asyncio.wait_for(engine.response_validator.validate(text),2.5)
            if not decision.allowed or decision.blocked: raise Refusal(422,'speech_not_approved')
        except TimeoutError: raise Refusal(503,'validation_unavailable')
        if not current() or engine._capture_cancel_scope(sid)!=initial_scope:raise Refusal(409,'state_changed')
        if self.worker and not self.worker.done():
            self.worker.cancel()
            await asyncio.gather(self.worker,return_exceptions=True)
            if not current():raise Refusal(409,'state_changed')
            after=engine._capture_cancel_scope(sid)
            if after[2]!=initial_scope[2] or (after[0] is not None and after[0] is not initial_scope[0]) or (after[1] is not None and after[1] is not initial_scope[1]):
                raise Refusal(409,'state_changed')
            initial_scope=after
        self.phase='Генерация'
        async def run():
            handle=None;task=None
            def observe(event):
                nonlocal handle
                phase=event.get('state')
                if not current() and phase!='cancelled':return
                if phase=='planned':
                    handle=a._journal_audio_plan(sid,'OPERATOR_SPEECH',event.get('text'),'operator',
                                                 private=a._journal_private_output(sid))
                elif handle is not None:a._journal_audio_state(handle,phase)
            try:
                if not current() or engine._capture_cancel_scope(sid)!=initial_scope: return
                task=asyncio.create_task(engine.speak_text(sid,text,output_observer=observe,
                    ownership_guard=current, expected_scope=initial_scope))
                async with asyncio.timeout(35):
                    while not task.done():
                        if not current():raise asyncio.CancelledError
                        await asyncio.wait({task},timeout=.04)
                    result=await task
                if self.key==key:self.phase='Озвучено' if current() and result and result.chunks and not result.fallback_reason else 'Команда не принята'
            except (Exception,asyncio.CancelledError):
                if self.key==key:self.phase='Команда не принята'
                if handle is not None:a._journal_audio_state(handle,'cancelled')
            finally:
                if task and not task.done():
                    task.cancel();await asyncio.gather(task,return_exceptions=True)
                if self.key==key:self.rev+=1
        self.worker=asyncio.create_task(run())
    async def apply(self,b,etag):
        if not isinstance(b,dict) or type(b.get('request_id')) is not str:raise Refusal(422,'invalid_command')
        try: uuid.UUID(b['request_id'])
        except (ValueError,AttributeError):raise Refusal(422,'invalid_command')
        if self.lock.locked():raise Refusal(409,'command_in_progress')
        async with self.lock:
            c=self.scope();action=b.get('action')
            if not isinstance(action,str):raise Refusal(422,'invalid_command')
            if not self.allowed(c) or b.get('visit')!=self.ticket:raise Refusal(409,'state_changed')
            old=self.cache.get(b['request_id'])
            if old is not None:
                if old!=b:raise Refusal(409,'receipt_conflict')
                return self.snapshot()
            if etag!='"'+str(self.rev)+'"':raise Refusal(409,'revision_conflict')
            now=asyncio.get_running_loop().time();self.rates=[r for r in self.rates if now-r[0]<10.]
            if sum(now-t<1. for t,_ in self.rates)>=12 or action=='say' and sum(a=='say' for _,a in self.rates)>=4:raise Refusal(429,'too_many_commands')
            keys={'visit','request_id','action'}
            if action=='light':keys.update(('channel','on'))
            elif action=='say':keys.add('text')
            elif action not in ('release','blackout'):raise Refusal(422,'invalid_command')
            if set(b)!=keys:raise Refusal(422,'invalid_command')
            if action=='say':
                text=b['text']
                if type(text) is not str or not (1<=len(text.strip())<=280) or any(unicodedata.category(x).startswith('C') or x in '<>' for x in text):raise Refusal(422,'invalid_text')
                self.rates.append((now,action));await self.speak(c,text.strip())
            else:
                if action=='light' and (type(b['channel']) is not int or not 0<=b['channel']<18 or type(b['on']) is not bool):raise Refusal(422,'invalid_channel')
                self.rates.append((now,action));self.light(c,action,b)
            self.rev+=1;self.cache[b['request_id']]=dict(b)
            if len(self.cache)>64:self.cache.popitem(last=False)
            return self.snapshot()

def install_manual(api,stand):
    manager=ManualOwner(stand)
    def reply(o,n=200):return JSONResponse(o,status_code=n,headers={'Cache-Control':'no-store','Referrer-Policy':'no-referrer'})
    def auth(req):
        value=stand.settings.stand_access_token; toks=req.headers.getlist('x-stand-token')
        supplied=toks[0] if len(toks)==1 else req.cookies.get('stand_token','') if not toks else ''
        return bool(value and secrets.compare_digest(supplied.encode(),value.encode()))
    @api.get('/stand/operator/manual',include_in_schema=False)
    async def read(request:Request):
        if not auth(request):return reply({},401)
        return reply(manager.snapshot())
    @api.post('/stand/operator/manual',include_in_schema=False)
    async def post(request:Request):
        if not auth(request):return reply({},401)
        if stand.settings.mutation_auth_policy!='token_required':return reply({},503)
        try:
            origins=request.headers.getlist('origin')
            if (request.headers.get('sec-fetch-site','').lower()=='cross-site' or len(origins)>1
                    or not origins and not request.headers.get('x-stand-token')):raise ValueError()
            if origins and request.scope.get('state',{}).get('operator_origin_verified') is not True:
                if _origin(origins[0])!=_origin(f'{request.url.scheme}://{request.url.netloc}'):raise ValueError()
        except ValueError:return reply({},403)
        csrf=request.headers.getlist('x-operator-csrf'); tags=request.headers.getlist('if-match')
        if len(csrf)!=1 or not secrets.compare_digest(csrf[0].encode(),manager.csrf.encode()):return reply({},403)
        if len(tags)!=1:return reply({},428)
        if request.headers.get('content-type','').split(';',1)[0].strip().lower()!='application/json':return reply({},415)
        try:
            raw=bytearray()
            async with asyncio.timeout(3):
                async for part in request.stream():
                    if len(raw)+len(part)>2048:raise Refusal(413,'too_large')
                    raw.extend(part)
            return reply(await manager.apply(json.loads(raw,object_pairs_hook=_unique_object),tags[0]))
        except Refusal as e:return reply({'error':e.reason},e.status)
        except (TimeoutError,UnicodeError,ValueError,TypeError,RecursionError):return reply({},422)
        except (OSError,RuntimeError):return reply({},503)
    return manager
