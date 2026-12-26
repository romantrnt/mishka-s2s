"""Opt-in local operator owner. Never installed on a deployed stand by a preview build.

The real UART is only the sink; the scene engine stays alive while individual targets
are borrowed. A rig clear, fault or USB replacement wins. No firmware/optical ACK.
"""
import asyncio
from collections import OrderedDict
import json
import os
import secrets
import time
import unicodedata
import uuid
from dataclasses import replace
from threading import RLock

from fastapi import Request
from fastapi.responses import JSONResponse

from .lighting import LightingCommand
from .audio_interruption import retired_audio_scope
from .runtime_settings_control import _origin, _unique_object
from .validation import MockMiniLLMValidator
from .s2s import InputNormalizer

def targets(sink):
    raw = sink.snapshot()
    return [int(raw[str(i)]) for i in range(18)]

class Overlay:
    """One bounded binary manual lease above the canonical scene output.

    The first manual frame explicitly disables shared-fill projection. The
    canonical scene keeps its original per-channel projection policy, even
    while borrowed channels are hidden. Terminal/dark and successor owners
    revoke the override rather than reapplying a stale scene.
    """
    def __init__(self, sink, current):
        self.sink, self.current = sink, current
        self.lock = RLock()
        self.generation = self._generation()
        self.scene = self._desired()
        self.borrow = {}
        self.independent = False
        self.last_frame = None

    def __getattr__(self, key):
        return getattr(self.sink, key)

    def _generation(self):
        reader = getattr(self.sink, 'owner_generation', None)
        return reader() if callable(reader) else None

    def _desired(self):
        reader = getattr(self.sink, 'desired_frame', None)
        if callable(reader):
            return {c.element_id: c for c in reader()}
        return {i: LightingCommand(i, n) for i,n in enumerate(targets(self.sink))}

    @staticmethod
    def _signature(frame):
        return {i: (c.state, c.follow_fill) for i,c in frame.items()}

    def _same_sink_frame(self):
        return (self._generation() == self.generation and self.last_frame is not None
                and self._signature(self._desired()) == self.last_frame)

    def _submit(self, commands, *, receipt=False):
        frame = tuple(commands)
        submit = getattr(self.sink, 'submit_operator_batch', None)
        if receipt and callable(submit):
            result = submit(frame)
        else:
            self.sink.set_elements(frame)
            result = None
        self.last_frame = self._signature(self._desired())
        return result

    def _fence(self):
        invalidate = getattr(self.sink, 'invalidate_pending', None)
        if callable(invalidate):
            invalidate()
        self.generation = self._generation()

    def _drop(self):
        self.borrow.clear()
        self.independent = False
        self.last_frame = None

    def set_element(self, element_id, state, transition_ms=0):
        self.set_elements([LightingCommand(element_id,state,transition_ms)])

    def set_elements(self, commands):
        commands = tuple(commands)
        with self.lock:
            if self.independent and (not self.current() or self._generation() != self.generation):
                # If we still own the last submitted frame, fence old manual
                # writes before the successor frame. Never restore prior lit
                # targets under a new navigation/safety owner.
                owned = self._same_sink_frame()
                self._drop()
                if owned:
                    self._fence()
                    self.scene = {i: LightingCommand(i, 0) for i in range(18)}
                    self.scene.update((c.element_id,c) for c in commands)
                    self.sink.set_elements(tuple(self.scene.values()))
                    return
                self.scene = self._desired()
            self.scene.update((c.element_id,c) for c in commands)
            if not self.independent:
                self.sink.set_elements(commands)
                return
            actual = tuple(replace(c, follow_fill=False) for c in commands if c.element_id not in self.borrow)
            if actual:
                self._submit(actual)

    def manual(self, changes):
        with self.lock:
            if not self.current() or self._generation() != self.generation:
                raise ValueError("state_changed")
            if not self.independent:
                self.scene = self._desired()
                actual = {i: LightingCommand(i, c.state, 0, False) for i,c in self.scene.items()}
                actual.update({i: LightingCommand(i,n,0,False) for i,n in changes.items()})
                batch = tuple(actual.values())
            else:
                batch = tuple(LightingCommand(i,n,0,False) for i,n in changes.items())
            result = self._submit(batch, receipt=True)
            self.borrow.update(changes)
            self.independent = True
            return result

    def release(self):
        with self.lock:
            owned = self.independent and self.current() and self._same_sink_frame()
            if not owned:
                self.abandon()
                return None
            self._fence()
            self._drop()
            # Restore the latest canonical frame, including shared-fill policy.
            return self._submit((replace(c, transition_ms=0) for c in self.scene.values()), receipt=True)

    def abandon(self):
        with self.lock:
            owned = self.independent and self._same_sink_frame()
            self._drop()
            if owned:
                # The previous lease owns only its stale manual targets, not
                # the successor scene. Fail dark and invalidate pending writes.
                self.sink.clear_all()

    def clear_all(self, transition_ms=0):
        with self.lock:
            self._drop()
            self.scene = {i: LightingCommand(i,0,transition_ms) for i in range(18)}
            self.sink.clear_all(transition_ms)
            self.generation = self._generation()

    def invalidate_pending(self):
        with self.lock:
            if self.independent and self._same_sink_frame():
                self.abandon()
            else:
                self._drop()
                self.sink.invalidate_pending()
            self.generation = self._generation()

    async def write_dark_frame(self, commands, *, wait_s):
        commands=tuple(commands)
        with self.lock:
            if self.independent and self._same_sink_frame():
                self._fence()
            self._drop()
            self.scene = {c.element_id:c for c in commands}
            self.generation = self._generation()
        return await self.sink.write_dark_frame(commands, wait_s=wait_s)

class Refusal(Exception):
    def __init__(self,status,reason): self.status,self.reason=status,reason

class ManualOwner:
    def __init__(self,stand,enabled=None):
        self.stand=stand; self.enabled=os.getenv("MISHKA_MANUAL_CONTROLS")=="1" if enabled is None else enabled
        self.csrf=secrets.token_urlsafe(32); self.ticket=""; self.key=None; self.rev=0
        self.rates=[];self.cache=OrderedDict(); self.overlay=None; self.lease=None; self.worker=None
        self.phase=""; self.busy=False; self.lock=asyncio.Lock()
        self.light_receipts={}; self.last_light_request=None
        self.speech_receipt=None
    def context(self):
        s=self.stand; a=s.application; sid=s.active_session_id
        node=a.canonical_runtime.sessions.get(sid); record=a.sessions.get(sid)
        engine=a.bounded_s2s; output=getattr(s,"lighting_output",None)
        generation=getattr(output,'owner_generation',None)
        key=(sid,id(record),id(node),a._session_epochs.get(sid),
             getattr(a,'_profile_context_generations',{}).get(sid,0),
             getattr(node,'_navigation_epoch',0),getattr(node,'mode',None),getattr(node,'handset',None),
             getattr(s,'_hid_generation',0),getattr(s,'_handset_physical_edge_serial',0),
             getattr(s,'_lighting_fault_generation',0),id(output),generation() if callable(generation) else None,
             id(getattr(a,'_journal_visits',{}).get(sid)))
        return key,sid,node,record,engine,output
    @staticmethod
    def _speech_owner(key):
        # The physical writer advances its frame generation for every ordinary
        # lighting effect, including the frame emitted by this very utterance.
        # Keep endpoint identity, fault/hook epochs, mode and visit; discard
        # ONLY the replaceable frame generation (immediately before visit).
        return None if key is None else (*key[:-2],key[-1])

    def _verified_idle(self,c):
        """Read only the existing safe maintenance state; never create a visit."""
        _,sid,node,record,_,_=c
        stand=self.stand;app=stand.application
        if node is not None and (node.mode!='idle' or node.handset!='down'
                or getattr(node,'identity_request_id',None) or getattr(node,'silent_hold_active',False)
                or getattr(node,'pickup_ring_pending',False) or getattr(node,'pending_mode',None)):
            return False
        if record is not None and (getattr(record,'handset_up',True)
                or getattr(record,'state',None) not in {'IDLE','ENDED'}):
            return False
        last=getattr(app,'last_canonical_state',{}) or {}
        if (last.get('mode','idle')!='idle' or last.get('handset','down')!='down'
                or app._active_audio or getattr(app,'_identity_requests',{})
                or getattr(stand,'_physical_pending_count',1)!=0
                or getattr(stand,'_handset_down_timer',None) is not None):
            return False
        read=getattr(stand,'_input_diagnostics',None)
        if not callable(read):
            return False
        try:
            item=read()
            return bool(item.get('level_source')=='last_observed_hid'
                        and item.get('status')=='active' and item.get('space_pressed') is True
                        and item.get('pressed_buttons')==[] and item.get('input_desynchronized') is False
                        and all(item.get(k) is True for k in ('physical_ready','reader_alive','semantic_input_accepted')))
        except (OSError,ValueError,TypeError,AttributeError):
            return False

    def allowed(self,c):
        # Authorization always runs a fresh physical check. Only the purely
        # synchronous display projection below shares one observation.
        return self._allows(c, self.stand.physical_hardware_ready)

    def _allows(self,c,ready):
        _,_,node,record,_,out=c
        alerts=getattr(getattr(self.stand,'operator',None),'has_active_alerts',None)
        settings=getattr(self.stand,'settings',None)
        policy_ok=(settings is None or (getattr(settings,'mutation_auth_policy',None)=='token_required'
                   and bool(getattr(settings,'stand_access_token',None))))
        if not (self.enabled and policy_ok and out and not getattr(self.stand,'_closed',True)
                and getattr(self.stand.application,'_runtime_maintenance',None) is None
                and not (callable(alerts) and alerts())
                and ready()):
            return False
        if any(other is not node and (getattr(other,'interaction_open',False)
                or getattr(other,'safety_severity','none')!='none')
                for other in self.stand.application.canonical_runtime.sessions.values()):
            return False
        if node is None or node.mode=='idle':
            return self._verified_idle(c)
        return bool(record and node.mode not in {
                     "safety_stop","support_intake","wellbeing_check","complaint_intake","session_closed","profile_ready"}
                    and getattr(node,'safety_severity','none')=='none'
                    and not getattr(node,"support_alert_kind",None) and not getattr(node,"non_critical_alert_kind",None)
                    and not getattr(node,"safety_stop",False))
    def voice_allowed(self,c):
        return self._allows_voice(c, lambda: self.allowed(c))

    def _allows_voice(self,c,eligible):
        _,sid,node,record,e,_=c
        v=getattr(e,'response_validator',None)
        return bool(node is not None and record is not None and eligible()
           and node.mode=="bear_dialogue" and node.handset=="up" and node.audio_open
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
        if not p:return None
        led=self.stand.application.led
        try:
            if led.output is p and led.exhibition_effects.output is p and self.stand.lighting_output is p.sink:
                return p.release() if restore else p.abandon()
            if p.independent and p._generation()==p.generation:
                # The physical sink was replaced; fence its older native
                # queue without issuing a new command to the retired device.
                invalidate=getattr(p.sink,'invalidate_pending',None)
                if callable(invalidate):invalidate()
            p._drop()
            return None
        except (OSError,ValueError,RuntimeError,BufferError):
            if restore:
                raise
            # A disconnected owner cannot be restored; drop the lease even
            # when its old sink cannot accept a cleanup frame.
            return None
        finally:
            if led.output is p:led.output=p.sink
            if led.exhibition_effects.output is p:led.exhibition_effects.output=p.sink
            self.overlay=None
    def scope(self):
        c=self.context()
        if c[0]!=self.key:
            changed_visit = self._speech_owner(c[0]) != self._speech_owner(self.key)
            self.detach(False)
            if changed_visit:
                if self.worker and not self.worker.done():self.worker.cancel()
                self.phase="";self.speech_receipt=None;self.ticket=secrets.token_urlsafe(12)
                self.cache.clear()
            self.rev+=1;self.light_receipts.clear();self.last_light_request=None
            c=self.context();self.key=c[0]
        return c
    def _light_receipt(self, request_id):
        if request_id is None:return None
        row=self.light_receipts.get(request_id)
        if row is None:return None
        sink,result=row
        written=False
        if result is None:
            status='accepted_unconfirmed'
        else:
            future,generation=result
            current=getattr(sink,'owner_generation',lambda:None)()==generation
            if not current:
                status='superseded'
            elif not future.done():
                status='queued'
            else:
                written=bool(not future.cancelled() and future.result())
                status='host_written' if written else 'not_written'
        return {'request_id':request_id,'status':status,'accepted':True,
                'host_write_completed':written,'firmware_acknowledged':False,'optical_verified':False}
    def _observed_readiness(self,c):
        # The display reads the live, potentially expensive USB/PortAudio
        # result once per snapshot. This is not a cache or an admission lease.
        try:
            return c[5] is not None and bool(self.stand.physical_hardware_ready())
        except (ValueError,TypeError,KeyError,AttributeError,OSError,RuntimeError):
            return False

    def snapshot(self,request_id=None):
        # Ordering metadata only. Read the panel capture floor BEFORE any
        # slower hardware/readiness inspection. Never hold the panel lock
        # across I/O or grant manual command authority from this metadata.
        panel_order=None
        lock=getattr(self.stand,'_panel_snapshot_lock',None)
        if lock is not None:
            with lock:
                panel_order={'instance_id':self.stand._panel_instance_id,
                             'revision':self.stand._panel_snapshot_revision}
        c=self.scope(); ready=self._observed_readiness(c)
        allowed=self._allows(c, lambda: ready)
        if not allowed and self.overlay:
            self.detach(False);c=self.scope()
            # Revoking an overlay changes the owner/frame; re-observe it.
            ready=self._observed_readiness(c);allowed=self._allows(c, lambda: ready)
        try:
            vals=targets(c[5]) if ready else None
        except (ValueError,TypeError,KeyError,AttributeError,OSError): vals=None
        # A partial/lost physical observation cannot appear writable or offer
        # speech. Mutating requests still pass the original fresh guards.
        allowed=bool(allowed and vals is not None)
        known=getattr(getattr(c[5],'adapter',None),'known_wire_targets',None)
        wire=list(known()) if vals is not None and callable(known) else None
        sr=dict(self.speech_receipt) if self.speech_receipt else None
        handset='unknown'
        if vals is not None:
            node=c[2]
            if node is not None and hasattr(node,'handset'):
                handset=node.handset
            elif (allowed and (node is None or node.mode=='idle')) or self._verified_idle(c):
                handset='down'
        return dict(**({'panel_order':panel_order} if panel_order is not None else {}),
          speech_phase=sr['status'] if sr else 'idle',
          speech_active=bool(sr and sr['status'] in {'generating','playing'}),
          speech_reason=sr['reason'] if sr else '',speech_receipt=sr,
          online=vals is not None,writable=allowed,
          speech=allowed and self._allows_voice(c, lambda: self._allows(c, lambda: ready)),
          channels=vals,wire_channels=wire,channel_semantics='desired_binary_targets',
          handset=handset,
          visit=self.ticket,revision=str(self.rev),csrf=self.csrf,
          manual=bool(self.overlay and self.overlay.borrow),independent=bool(self.overlay and self.overlay.independent),
          phase=self.phase,light_receipt=self._light_receipt(request_id or self.last_light_request),
          firmware_acknowledged=False,optical_verified=False,
          reason='' if allowed else 'Управление недоступно')
    def light(self,c,action,b):
        if action=='release':
            if self.overlay is None:raise Refusal(409,'lighting_owner')
            # A normal release fences pending manual writes; preserve the
            # same request scope for its explicit, canonical restore receipt.
            result=self.detach(True);self.key=self.context()[0]
            return result
        led=self.stand.application.led; actual=c[5]; k=c[0]
        created=False
        if self.overlay is None:
            if led.output is not actual or led.exhibition_effects.output is not actual:raise Refusal(409,"lighting_owner")
            def current():
                n=self.context()
                return n[0]==k and self.allowed(n) and self.stand.application.led.output is self.overlay and self.overlay is not None
            self.overlay=Overlay(actual,current); led.output=led.exhibition_effects.output=self.overlay
            created=True
        elif led.output is not self.overlay or led.exhibition_effects.output is not self.overlay:
            self.detach(False); raise Refusal(409,"lighting_owner")
        try:
            result=self.overlay.manual(dict.fromkeys(range(18),0) if action=='blackout' else {b['channel']:int(b['on'])})
        except BufferError as exc:
            if created:self.detach(False)
            raise Refusal(409,'lighting_busy') from exc
        except ValueError as exc:
            if created:self.detach(False)
            if str(exc)=='state_changed':raise Refusal(409,'state_changed') from exc
            raise
        except Exception:
            if created:self.detach(False)
            raise
        if self.lease is None:
            # One absolute 30 s lease; repeated writes cannot keep it alive.
            def expire():
                try:self.detach(True)
                except (OSError,ValueError,RuntimeError):self.detach(False)
                self.rev+=1
            self.lease=asyncio.get_running_loop().call_later(30,expire)
        return result
    async def speak(self,c,text,request_id=None):
        if not self.voice_allowed(c):raise Refusal(409,'voice_unavailable')
        s=self.stand; a=s.application; sid=c[1];engine=c[4]; key=self._speech_owner(c[0])
        guard=s._audio_owner_guard(sid,physical=True)
        initial_scope=engine._capture_cancel_scope(sid)
        text=InputNormalizer().normalize(text)
        if (not text or len(text)>280 or InputNormalizer().normalize(text)!=text
                or any(unicodedata.category(x).startswith("C") or x in "<>" for x in text)):
            raise Refusal(422,"invalid_text")
        def current():
            n=self.context()
            return self._speech_owner(n[0])==key and self.voice_allowed(n) and guard()
        requested_at=time.monotonic()
        try:
            # Use the same configured validator deadline as ordinary speech.
            # A second, shorter timer used to discard valid answers from a warm-up.
            decision=await engine.response_validator.validate(text)
            if getattr(decision,'source',None) in {'validator_timeout','validator_error'}:
                raise Refusal(503,'validation_unavailable')
            if not decision.allowed or decision.blocked: raise Refusal(422,'speech_not_approved')
        except TimeoutError: raise Refusal(503,'validation_unavailable')
        validated_at=time.monotonic()
        after=engine._capture_cancel_scope(sid)
        # A previous response may naturally retire while this command undergoes
        # validation. Same visit and generation, no successor: accept it
        # without requiring the operator to find a tiny window of silence.
        if not current() or not retired_audio_scope(initial_scope,after):raise Refusal(409,'state_changed')
        initial_scope=after
        if self.worker and not self.worker.done():
            self.worker.cancel()
            await asyncio.gather(self.worker,return_exceptions=True)
            if not current():raise Refusal(409,'state_changed')
            after=engine._capture_cancel_scope(sid)
            if not retired_audio_scope(initial_scope,after):
                raise Refusal(409,'state_changed')
            initial_scope=after
        receipt={'request_id':request_id,'status':'generating','reason':'',
                 'validation_ms':round((validated_at-requested_at)*1000,2),
                 'request_to_host_pcm_ms':None,'validated_to_host_pcm_ms':None,
                 'host_pcm_started':False,'host_pcm_completed':False,'pcm_samples':0}
        self.speech_receipt=receipt
        self.phase='Генерация'
        def mark(status,reason=''):
            if self.speech_receipt is receipt:
                receipt.update(status=status,reason=reason)
                self.phase={'generating':'Генерация','playing':'Воспроизведение',
                            'completed':'Озвучено'}.get(status,'Команда не принята')
        async def run():
            handle=None;task=None
            def observe(event):
                nonlocal handle
                phase=event.get('state')
                if not current() and phase!='cancelled':return
                if phase=='planned':
                    handle=a._journal_audio_plan(sid,'OPERATOR_SPEECH',event.get('text'),'operator',
                                                 private=a._journal_private_output(sid))
                elif phase=='started' and event.get('operator_pcm_written'):
                    written_at=time.monotonic()
                    if not receipt['host_pcm_started']:
                        receipt['request_to_host_pcm_ms']=round((written_at-requested_at)*1000,2)
                        receipt['validated_to_host_pcm_ms']=round((written_at-validated_at)*1000,2)
                    receipt['host_pcm_started']=True;mark('playing')
                    if handle is not None:a._journal_audio_state(handle,'started')
                elif phase=='completed':
                    samples=event.get('operator_pcm_samples',0)
                    if type(samples) is int and samples>0:
                        receipt.update(host_pcm_started=True,host_pcm_completed=True,pcm_samples=samples)
                    if handle is not None:a._journal_audio_state(handle,'completed' if receipt['host_pcm_completed'] else 'failed')
                elif handle is not None:a._journal_audio_state(handle,phase)
            try:
                available=engine._capture_cancel_scope(sid)
                if not current() or not retired_audio_scope(initial_scope,available):
                    mark('interrupted','state_changed');return
                task=asyncio.create_task(engine.speak_text(sid,text,output_observer=observe,
                    ownership_guard=current, expected_scope=available))
                # Bounded by the actual configured synthesis/playback deadlines as well.
                async with asyncio.timeout(max(35., float(getattr(getattr(engine,'config',None),'playback_timeout_s',35.))+5.)):
                    while not task.done():
                        if not current():raise asyncio.CancelledError
                        await asyncio.wait({task},timeout=.04)
                    result=await task
                if not current():mark('interrupted','state_changed')
                elif result and result.chunks and not result.fallback_reason and receipt['host_pcm_completed']:
                    mark('completed')
                else:mark('error','playback_unconfirmed')
            except asyncio.CancelledError:
                mark('interrupted','state_changed')
                if handle is not None:a._journal_audio_state(handle,'cancelled')
            except Exception:
                mark('error','playback_failed')
                if handle is not None:a._journal_audio_state(handle,'failed')
            finally:
                if task and not task.done():
                    task.cancel();await asyncio.gather(task,return_exceptions=True)
                if self.speech_receipt is receipt:self.rev+=1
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
                return self.snapshot(b['request_id'])
            if etag!='"'+str(self.rev)+'"':raise Refusal(409,'revision_conflict')
            now=asyncio.get_running_loop().time();self.rates=[r for r in self.rates if now-r[0]<10.]
            if action!='release' and (sum(now-t<1. for t,_ in self.rates)>=12
                    or action=='say' and sum(a=='say' for _,a in self.rates)>=4):raise Refusal(429,'too_many_commands')
            keys={'visit','request_id','action'}
            if action=='light':keys.update(('channel','on'))
            elif action=='say':keys.add('text')
            elif action not in ('release','blackout'):raise Refusal(422,'invalid_command')
            if set(b)!=keys:raise Refusal(422,'invalid_command')
            if action=='say':
                text=b['text']
                if type(text) is not str or not (1<=len(text.strip())<=280) or any(unicodedata.category(x).startswith('C') or x in '<>' for x in text):raise Refusal(422,'invalid_text')
                self.rates.append((now,action));await self.speak(c,text.strip(),b['request_id'])
            else:
                if action=='light' and (type(b['channel']) is not int or not 0<=b['channel']<18 or type(b['on']) is not bool):raise Refusal(422,'invalid_channel')
                # A release is always available to the active lease, but
                # never grows the rate list or sends repeated empty frames.
                if action!='release':self.rates.append((now,action))
                result=self.light(c,action,b)
                self.last_light_request=b['request_id'];self.light_receipts[b['request_id']]=(c[5],result)
            self.rev+=1;self.cache[b['request_id']]=dict(b)
            if len(self.cache)>64:
                oldest,_=self.cache.popitem(last=False);self.light_receipts.pop(oldest,None)
            return self.snapshot(b['request_id'])

def install_manual(api,stand):
    manager=ManualOwner(stand)
    # Native maintenance observation needs the actual manual lease without
    # invoking snapshot(), which can reconcile/revoke an old overlay.
    stand._manual_control_owner=manager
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
