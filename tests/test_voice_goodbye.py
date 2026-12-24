"""End-to-end farewell routing with controlled PCM and synthetic identities. No hardware, interaction with users or external speech provider."""


import asyncio
from contextlib import asynccontextmanager

import pytest

from app.foundation.input_adapters import KeyboardHIDInputAdapter
from app.foundation.lighting import PhysicalLightingOutput, SerialLightingAdapter
from app.foundation.s2s import PCMPlaybackResult
from app.foundation.stand import UARTLEDController
from test_hid_dispatch_races import settle_physical_inputs
from test_lighting_scenario_wire import Wire
from test_panel_session_actions import PanelStand


pytestmark = pytest.mark.asyncio


@asynccontextmanager
async def phone(tmp_path, *, card=False, silent=True, name="Саша", age=5, stream=True):
    """Real HID event path and UART encoder. The panel and the wire are fixtures."""
    h = PanelStand(tmp_path, identity=card)
    stand, clock = h.stand, h.harness.clock

    async def consume(chunks, *, on_chunk, owner_current):
        total = count = 0
        async for part in chunks:
            assert owner_current()
            await on_chunk(count, part)
            count += 1
            total += len(part.samples)
        return PCMPlaybackResult(0, total, bool(total), bool(total))

    if stream:
        h.app.audio._private_stream_play = stand._headless_pcm_stream_play
        stand.playback.play_stream = consume
    wire = Wire()
    adapter = SerialLightingAdapter("/synthetic-only", transport=wire)
    adapter.open()
    out = PhysicalLightingOutput(adapter)
    h.qawire, h.qaoutput = wire, out
    stand.lighting_output = out
    h.app.led = UARTLEDController(None, output=out, monotonic_now=clock.now, background_scheduler=False)
    stand._admits_physical_users = lambda: True
    stand._physical_loop = asyncio.get_running_loop()
    stand._hid_generation = 1
    hid = KeyboardHIDInputAdapter("/synthetic-only", lambda e: stand._on_physical_input(e, 1))
    hid._known_levels.add(57)
    hid._pressed.add(57)
    events = []
    inject = stand.inject_physical

    async def record(payload):
        response = await inject(payload)
        events.append(response["reason"])
        return response

    stand.inject_physical = record

    async def edge(key, down):
        hid.feed_key(key + 1 if key else 57, int(down), timestamp=clock.now())
        await settle_physical_inputs(stand)
        out.flush()

    async def advance(seconds):
        end = clock.now() + seconds
        while clock.now() < end - 1e-8:
            clock.advance(min(.05, end - clock.now()))
            await h.app.expire_identity_leases()
            h.app.led.advance_effects(clock.now())
            await h.app.flush_welcome_timers()
            await h.app.flush_silent_hold_timers()
            await h.app.flush_game_timers()
        out.flush()

    async def tap(key, duration=.08):
        await edge(key, True)
        await advance(duration)
        await edge(key, False)

    try:
        if card:
            from test_profile_onboarding import card as fixture_card
            h.client.value = fixture_card(name=name, age=age)
            h.client.events.append({"kind": "patient_ready"})
            await h.boundary.step()
            assert h.state.profile_status == "identified"
        if silent:
            await tap(6,5.2)
            assert h.state.mode=="menu_ready"
            await advance(.82)
        yield h, tap, edge, advance, events
    finally:
        await h.close()
        out.close()
        adapter.close()


def lease(h):
    return dict(h.app._active_audio.get("stand", {}))


def enabled(h):
    return h.stand.panel_snapshot()["session"]["enabled_buttons"]


async def stale(h, callback):
    """A late callback must not re-own the story or the next menu's audio."""
    before = lease(h)
    result = await h.done(callback)
    assert result["reason"] == "stale_exhibition_audio_completion"
    assert before == lease(h)



import tempfile, json
from pathlib import Path
from app.foundation.s2s import MockSpeechRecognizer
from test_game_audio_reminder_race import SPEECH, SILENCE

async def talk(h, text, confidence=.99, data=SPEECH+SILENCE):
    h.app.s2s_audio.recognizer=MockSpeechRecognizer(text, confidence)
    sequence=max(1,h.app.sessions.get("stand").last_sequence) + 1
    result=await h.app.receive_audio_async("stand",data,sequence,wait_for_turn=True)
    tasks=tuple(h.app._audio_completions.get("stand",()))
    if tasks:await asyncio.wait_for(asyncio.gather(*tasks),2)
    return result


from app.foundation.domain import Event
from app.foundation.s2s import AudioChunk

async def dialogue(h,tap,edge,adv):
    await tap(6); await adv(.12)
    await edge(0,False);await adv(.12)
    assert h.state.active_audio_id == 'RINGTONE'
    await h.done();await adv(.15)
    assert h.state.active_audio_id == 'DIALOGUE_INTRO'
    await h.done();await adv(1.3)
    assert h.state.mode=='bear_dialogue' and not lease(h)

def sink(h):
    before = len(h.app.bounded_s2s.tts.texts)
    h.seen=[]
    h.plans=[]
    h.app._journal_audio_plan=lambda *args,**kw:h.plans.append([args[1],args[2],kw.get('private')])
    def play(handle,pcm):
        binding = h.state.profile_ref,h.state.identity_request_id
        valid = h.stand._pcm_owner_current(handle,binding)
        h.seen.append((handle.response_id,valid,len(pcm.samples),handle,binding))
        if not valid: raise RuntimeError("scope rejected")
    h.app.audio.play_pcm_owned=play
    return before

async def failure(h,cb):
    h.stand._audio_event_sequence+=1
    seq=h.stand._audio_event_sequence; t=h.harness.clock.now()
    return await h.app.receive_async(Event("AudioFailed","stand",seq,t,"simulator_audio",
        {**cb,"response_id":cb["content_id"],"error_code":"fixture_failure"},f"simulator-audio:{seq}",t))


async def scene(h,tap,edge,adv,key):
    await dialogue(h,tap,edge,adv)
    if key==6:return
    await tap(7);await adv(.22)
    for _ in range(5):
        if not lease(h):break
        await h.done();await adv(.22)
    assert h.state.mode=='root_menu'
    if key==0:return
    await tap(key);await adv(.22)
    for _ in range(5):
        if not lease(h):break
        await h.done();await adv(.22)

def point(h):
    h.qaoutput.flush()
    st=h.state
    app=h.app
    return {'state':st.mode if st else 'reset', 'speech':st.active_audio_id if st else None,
            'handset':st.handset if st else None, 'btn': enabled(h) if st else [],
            'phase':app.runtime_status.get('dialogue_lighting_phase'),
            'expected':st.expected_inputs if st else [], 'sub':st.substate if st else None,
            'wire':sorted(h.qawire.snapshot()),'fx':h.app.led.exhibition_effects.effect,
            'frames':len(h.qawire.lines),'accepting':h.stand._interaction_audio_accepting(),
            'owner':bool(lease(h))}

async def drain(h,adv):
    for _ in range(4):
        if not lease(h): break
        await h.done();await adv(.20)

async def ordinary(h,tap,edge,adv,setup):
    """Normal lift, authoritative fallback time, simulated onboarding callback.
    No accelerated physical welcome (that relies on a drain callback)."""
    await edge(0,False)
    await adv(4.91)
    assert h.state.active_audio_id == 'WELCOME_RING'
    await h.done()
    await adv(.15)
    if setup == 'rfid':
        assert h.state.active_audio_id in {'PERSONAL_WELCOME','PHRASE_001'}
        await h.done()
    else:
        assert h.state.mode == 'exhibition_name_question'
        await h.done()
        assert h.state.mode == 'exhibition_name_capture'
        if setup == 'skip':
            await h.control('skip_interview')
        else:
            if lease(h):
                await h.done()
            if setup == 'named':
                await talk(h,'Меня зовут Саша')
                assert h.state.onboarding_name_collected
            else:
                await tap(7)
            assert h.state.mode == 'exhibition_age_prompt'
            await h.done()
            await tap(5)
            assert h.state.mode == 'exhibition_age_complete'
            await h.done()
            assert h.state.mode == 'exhibition_onboarding_complete'
            await adv(1.0)
            h.stand._audio_event_sequence+=1
            seq=h.stand._audio_event_sequence
            t=h.harness.clock.now()
            token=h.app.sessions.get("stand").cancellation_token
            await h.app.receive_async(Event("ExhibitionOnboardingComplete","stand",seq,t,
                "simulator_tutorial",{"token":token},f"simulator-tutorial:{seq}",t))
    if setup in ('rfid','skip'):
        assert h.state.mode == 'exhibition_menu_tutorial_prompt'
        await h.done()
    assert h.state.mode == 'exhibition_menu_tutorial_buttons'
    assert h.state.active_audio_id == 'SECTION_ROOT'
    await tap(6)
    assert h.state.active_audio_id == 'DIALOGUE_INTRO'
    await h.done()
    await adv(1.3)
    assert h.state.mode == 'bear_dialogue' and not lease(h)

GOODBYE = "DIALOGUE_GOODBYE"
TITLE = "SECTION_ROOT"
ALL_BUTTONS = list(range(1,8))


def received(h):
    return [cid for cid,valid,n,*_ in h.seen if valid and n > 0]


def check_farewell(h, text_index, expected=None):
    assert h.state.mode == "bear_dialogue"
    assert h.state.active_audio_id == GOODBYE
    assert lease(h)["content_id"] == GOODBYE
    assert received(h) == [GOODBYE]
    assert h.plans == [[GOODBYE,None,True]]
    assert point(h)["phase"] == "output"
    if expected is not None:
        assert h.app.bounded_s2s.tts.texts[text_index:] == [expected]


async def finish(h,adv,*,first_home):
    callback = lease(h)
    result = await h.done()
    assert result["reason"] == "dialogue_goodbye_finished"
    assert h.state.mode == "root_menu" and enabled(h) == ALL_BUTTONS
    assert h.state.active_audio_id == TITLE
    assert received(h) == [GOODBYE,TITLE]
    assert h.plans[-1] == [TITLE,"Ты в главном меню.",False]
    await stale(h, callback)
    await h.done()
    if first_home:
        assert not h.state.root_menu_heard and not h.state.root_listing_pending
    assert not lease(h)
    await adv(9.1)
    await h.app.flush_dialogue_hints()
    assert h.state.mode == "root_menu" and enabled(h) == ALL_BUTTONS
    assert not lease(h) and received(h) == [GOODBYE,TITLE]
    assert point(h)["wire"] == [1,3,5,6,9,10,13,14,16]


@pytest.mark.parametrize("card,age,name",[
    (True,2,"Саша"),(True,5,"Саша"),(True,7,"Саша"),
    (True,5,None),(False,None,None)])
async def test_silent_pickup_owned_goodbye(tmp_path,card,age,name):
    async with phone(tmp_path,card=card,age=age,name=name) as (h,tap,edge,adv,_):
        await dialogue(h,tap,edge,adv)
        index = sink(h)
        await adv(4.0)
        await h.app.flush_dialogue_hints()
        assert point(h)["accepting"] and not lease(h)
        result = await talk(h,"Мишка, пока")
        assert result["reason"] == "dialogue_goodbye"
        if name:
            assert name not in json.dumps(result.get("outputs"),ensure_ascii=False,default=str)
        word = "Пока, Саша." if name else "Пока."
        tail = "До встречи!" if age == 2 else "Буду рад слышать тебя снова."
        check_farewell(h,index,f"{word} {tail}")
        await finish(h,adv,first_home=True)


@pytest.mark.parametrize("setup",["rfid","named","guest","skip"])
async def test_normal_lift_and_home_title(tmp_path,setup):
    async with phone(tmp_path,card=setup=="rfid",silent=False) as (h,tap,edge,adv,_):
        await ordinary(h,tap,edge,adv,setup)
        index = sink(h)
        await talk(h,"Мишка, пока")
        word = "Пока, Саша." if setup in ("rfid","named") else "Пока."
        check_farewell(h,index,word+" Буду рад слышать тебя снова.")
        await finish(h,adv,first_home=False)


@pytest.mark.parametrize("text",["Пока.", "Мишка пока", "Мишка, до свидания!",
    "До свидания, Мишка!", "Пока-пока!", "Спасибо, Мишка, пока!",
    "Я устал. Пока.", "Я устала. Пока, Мишка.", "Мне пора идти. До встречи!",
    "Ну, я пойду. Пока!", "Мишка, мне уже пора. До свидания!"])
async def test_whole_utterances_only(tmp_path,text):
    async with phone(tmp_path,card=True) as (h,tap,edge,adv,_):
        await dialogue(h,tap,edge,adv)
        index = sink(h)
        await talk(h,text)
        check_farewell(h,index,"Пока, Саша. Буду рад слышать тебя снова.")


@pytest.mark.parametrize("text",[
    "Пока я рисую, расскажи про кота.",
    "Я устал.", "Я устал пока не знаю.", "Ты пока не уходи.", "Пока я пойду, расскажи про рыб.",
    "Я устала, пока ехала в гости.", "Мне пора?", "Я пойду, пока светло.",
    "Я сказал «пока».","«Мишка, пока».","Не уходи, Мишка.",
    "Мишка, пока не уходи","Я пока не знаю.","Не хочу с тобой прощаться.",
    "Мама сказала: Мишка, пока.","Мы с тобой пока друзья?"])
async def test_negated_subordinate_or_reported(tmp_path,text):
    async with phone(tmp_path,card=True) as (h,tap,edge,adv,_):
        await dialogue(h,tap,edge,adv)
        sink(h)
        await talk(h,text)
        assert h.state.mode == "bear_dialogue" and GOODBYE not in received(h)


@pytest.mark.parametrize("text", ["Назад","Стоп","Вернись в меню."])
async def test_explicit_navigation_stays_immediate(tmp_path,text):
    async with phone(tmp_path,card=True) as (h,tap,edge,adv,_):
        await dialogue(h,tap,edge,adv)
        sink(h)
        await talk(h,text)
        assert h.state.mode == "root_menu" and received(h) == [TITLE]


@pytest.mark.parametrize("text,reason",[
    ("Мишка, пока. Позови взрослого!","help_requested"),
    ("Мишка, пока. Мне трудно дышать.","urgent_safety"),
    ("Мне трудно дышать, пока.","urgent_safety"),
    ("Я устал. Пока. Мне трудно дышать.", "urgent_safety"),
    ("Мне пора. Пока. Позови взрослого!", "help_requested"),
    ("Мне нужна помощь.","help_requested")])
async def test_higher_priority_in_same_utterance(tmp_path,text,reason):
    async with phone(tmp_path,card=True) as (h,tap,edge,adv,_):
        await dialogue(h,tap,edge,adv)
        sink(h)
        result = await talk(h,text)
        assert result["reason"] == reason
        assert h.state.mode == "safety_stop" and h.state.active_audio_id == "PHRASE_091"
        assert not {GOODBYE,TITLE}.intersection(received(h))


async def test_low_confidence_retry_then_clear_goodbye(tmp_path):
    async with phone(tmp_path,card=True) as (h,tap,edge,adv,_):
        await dialogue(h,tap,edge,adv)
        sink(h)
        r = await talk(h,"Мишка, пока",.12)
        assert r["reason"]=="audio_retry" and h.state.active_audio_id=="DIALOGUE_RECOVERY"
        assert GOODBYE not in received(h)
        await h.done()
        await adv(1.3)
        idx=sink(h)
        await talk(h,"Мишка, пока")
        check_farewell(h,idx,"Пока, Саша. Буду рад слышать тебя снова.")


async def test_name_registry_uses_complete_pcm_owner(tmp_path):
    async with phone(tmp_path,card=True,name="Полина") as (h,tap,edge,adv,_):
        await dialogue(h,tap,edge,adv)
        class Registry:
            def resolve(self,name,case):
                return AudioChunk((.1,.2)*240,24000,1) if name=="Полина" else None
        h.app.name_audio_registry=Registry()
        index=sink(h)
        await talk(h,"Мишка, пока")
        check_farewell(h,index)
        assert h.app.bounded_s2s.tts.texts[index:]==["Пока,","Буду рад слышать тебя снова."]
        assert h.seen[0][2] >= 480


async def test_identified_without_personalization_is_anonymous(tmp_path):
    async with phone(tmp_path,card=True) as (h,tap,edge,adv,_):
        await dialogue(h,tap,edge,adv)
        h.state.identity_capabilities=tuple(x for x in h.state.identity_capabilities if x!="personalize")
        index=sink(h)
        await talk(h,"Мишка, пока")
        check_farewell(h,index,"Пока. Буду рад слышать тебя снова.")

@pytest.mark.parametrize("event",["old_lease","dupe","dwell","tap1","tap5","tap6"])
async def test_unrelated_or_repeated_input_cannot_replace_the_exit(tmp_path,event):
    async with phone(tmp_path,card=True) as (h,tap,edge,adv,_):
        await dialogue(h,tap,edge,adv)
        idx=sink(h)
        await talk(h,"Мишка, пока")
        cb=lease(h)
        if event == "old_lease":
            await stale(h,dict(cb,playback_lease="bogus"))
        elif event=="dupe":
            assert (await talk(h,"Пока."))["reason"] == "dialogue_goodbye_waiting"
        elif event=="dwell":
            await adv(9.2)
            await h.app.flush_dialogue_hints()
        else:
            await tap(int(event[-1]))
            await adv(.2)
        assert lease(h)==cb
        check_farewell(h,idx,"Пока, Саша. Буду рад слышать тебя снова.")
        await finish(h,adv,first_home=True)


@pytest.mark.parametrize("event",["back","down","clear","urgent","help","continue","newrun","failed"])
async def test_interruption_revokes_old_output_and_old_callback(tmp_path,event):
    async with phone(tmp_path,card=True) as (h,tap,edge,adv,_):
        await dialogue(h,tap,edge,adv)
        idx=sink(h)
        await talk(h,"Мишка, пока")
        check_farewell(h,idx,"Пока, Саша. Буду рад слышать тебя снова.")
        cb=lease(h)
        _,_,_,handle,binding=h.seen[0]
        if event=="back":
            await tap(7)
        elif event in ("down","newrun"):
            await edge(0,True)
            await adv(.48)
            if event=="newrun":
                await edge(0,False)
                await adv(.42)
        elif event=="clear":
            h.client.events.append({"kind":"clear","reason_code":"scan_started"})
            await h.boundary.step()
        elif event in ("urgent","help","continue"):
            text,reason={"urgent":("Мне трудно дышать","urgent_safety"),
                         "help":("Позови взрослого!","help_requested"),
                         "continue":("Не уходи!","dialogue_turn")}[event]
            assert (await talk(h,text))["reason"] == reason
        else:
            assert (await failure(h,cb))["reason"]=="dialogue_goodbye_failed"
        assert not h.stand._pcm_owner_current(handle,binding)
        mode=h.state.mode if h.state else None
        before=lease(h)
        await h.done(cb)
        assert lease(h)==before and (h.state.mode if h.state else None)==mode
        target={"back":"root_menu","down":None,"clear":"session_closed","urgent":"safety_stop",
                "help":"safety_stop","continue":"bear_dialogue","newrun":"voice_welcome","failed":"root_menu"}
        assert mode==target[event]
        if event in ("back","failed"):
            assert received(h)==[GOODBYE,TITLE] and enabled(h)==ALL_BUTTONS
        else:
            assert TITLE not in received(h)
        if event in ("help","urgent"):
            assert h.state.active_audio_id=="PHRASE_091"
        if event=="newrun":
            assert h.state.active_audio_id=="WELCOME_RING"


@pytest.mark.parametrize("event",["normal","back","five","down","clear","continue"])
async def test_render_not_yet_started_is_cancellable_with_honest_lighting(tmp_path,event):
    async with phone(tmp_path,card=True) as (h,tap,edge,adv,_):
        await dialogue(h,tap,edge,adv)
        assert point(h)["phase"]=="listening" and point(h)["accepting"]
        idx=sink(h)
        checkpoint,release=asyncio.Event(),asyncio.Event()
        tts=h.app.bounded_s2s.tts
        synth=tts.synthesize
        async def hold(*a,**kw):
            if a[0].startswith("Пока"):
                checkpoint.set()
                await release.wait()
            return await synth(*a,**kw)
        tts.synthesize=hold
        pending=asyncio.create_task(talk(h,"Мишка, пока"))
        try:
            # Base sends no such render at all. Do not convert an early return to a timeout.
            waiter=asyncio.create_task(checkpoint.wait())
            await asyncio.wait([pending,waiter],timeout=3,return_when=asyncio.FIRST_COMPLETED)
            assert checkpoint.is_set()
            assert not received(h)
            assert point(h)["phase"]=="processing" and point(h)["fx"]=="wave"
            if event=="back":
                await tap(7)
            elif event=="down":
                await edge(0,True)
            elif event=="five":
                await tap(5)
            elif event=="clear":
                h.client.events.append({"kind":"clear","reason_code":"scan_started"})
                await h.boundary.step()
            elif event=="continue":
                await talk(h,"Не уходи!")
        finally:
            release.set()
            waiter.cancel()
            await asyncio.gather(waiter,return_exceptions=True)
            await asyncio.wait_for(pending,4)
        if event in ("normal","five"):
            check_farewell(h,idx,"Пока, Саша. Буду рад слышать тебя снова.")
            await finish(h,adv,first_home=True)
        else:
            assert GOODBYE not in received(h)
            if event=="back":
                assert received(h)==[TITLE] and h.state.mode=="root_menu"
            elif event=="continue":
                assert h.state.mode=="bear_dialogue" and point(h)["phase"]=="listening"
            else:
                assert not received(h) and not point(h)["accepting"]


@pytest.mark.parametrize("condition",["tts_first","tts_all","silent"])
async def test_recover_before_dispatch_without_double_goodbye(tmp_path,condition):
    async with phone(tmp_path,card=True) as (h,tap,edge,adv,_):
        await dialogue(h,tap,edge,adv)
        sink(h)
        synth=h.app.bounded_s2s.tts.synthesize
        async def fail(*a,**kw):
            if condition=="tts_first" and not a[0].startswith("Пока"):
                return await synth(*a,**kw)
            raise RuntimeError("artificial render failure before PCM")
        if condition=="silent":
            h.app.voice_manifest.resolve=lambda *a,**kw:None
        h.app.bounded_s2s.tts.synthesize=fail
        result=await talk(h,"Мишка, пока")
        if condition!="silent":
            assert result["reason"]=="dialogue_goodbye_fallback" and h.state.active_audio_id=="PHRASE_012"
            cb=lease(h)
            await h.done()
            await stale(h,cb)
            assert h.state.active_audio_id==(TITLE if condition=="tts_first" else "PHRASE_008")
            await drain(h,adv)
        else:
            assert result["reason"]=="root_menu_audio_failed"
        assert GOODBYE not in received(h)
        assert h.state.mode=="root_menu" and enabled(h)==ALL_BUTTONS and not lease(h)

@pytest.mark.parametrize("age",[2,5,7])
async def test_goodbye_while_silence_invitation_queued(tmp_path,age):
    async with phone(tmp_path,card=True,age=age) as (h,tap,edge,adv,_):
        await dialogue(h,tap,edge,adv)
        await adv(11.0)
        await h.app.flush_dialogue_hints()
        old=lease(h)
        assert old.get("content_id")=="DIALOGUE_RECOVERY"
        idx=sink(h)
        result=await talk(h,"Мишка, пока")
        assert result["reason"]=="dialogue_goodbye"
        check_farewell(h,idx)
        await stale(h,old)
        await finish(h,adv,first_home=True)
