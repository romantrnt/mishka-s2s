"""Actual ordinary entry ownership and timing; all voices/inputs synthetic."""
import time
import json

import pytest

from test_opening_subject import setup,hear
from test_dialogue_json_contract import wire
from test_conversation_focus import statement
from test_night_starter_feeder_acceptance import capture_ports
from test_panel_session_actions import PanelStand
from test_handset_menu_refresh import silent_entry
from test_opening_subject_boundaries import drain
from test_dialogue_json_lifecycle import install
from test_home_mixed_help_confidence import pcm

CHILD="Сегодня мы сделали кормушку."
ANSWER="Теперь птицам будет где поесть."


def choose_previous_abrupt(monkeypatch):
    # Reproduce the exact formerly random animal question when it exists.
    previous="Какое животное тебе интересно?"
    monkeypatch.setattr("app.foundation.clinic_content.choice",
                        lambda lines:previous if previous in lines else lines[0])


@pytest.mark.asyncio
@pytest.mark.parametrize("band",["1-3","4-5","6-7"])
async def test_actual_button_six_acknowledges_first_and_listens_without_random_question(monkeypatch,tmp_path,band):
    choose_previous_abrupt(monkeypatch)
    h,_=await setup(monkeypatch,tmp_path,band,warmup=False)
    sid=h.state.session_id
    requests=wire(monkeypatch,statement(ANSWER))
    typed,generated=capture_ports(h)
    try:
        started=time.perf_counter()
        await h.key(6)
        elapsed_ms=(time.perf_counter()-started)*1000
        assert h.state.mode=="bear_dialogue" and h.state.active_audio_id=="DIALOGUE_INTRO"
        receipt=h.state.dialogue_memory.pending_spoken_prompt
        text=receipt.text
        print("ENTRY SYNTHETIC",band,round(elapsed_ms,1),repr(text))
        assert not requests and len(typed)==1 and typed[0][1].samples
        assert "speech" in h.state.expected_inputs
        assert "?" not in text and "животн" not in text and len(text.split())<=8
        assert h.state.dialogue_memory.opening_subject is None
        await h.done()
        assert h.app.conversation_contexts[sid].history==[("",text)]
        assert h.app.conversation_contexts[sid].turns==0
        assert not requests
        h.clock+=1
        assert await hear(h,CHILD)=="dialogue_turn"
        assert generated and h.app.conversation_contexts[sid].history[-1]==(CHILD,ANSWER)
        assert [m for m in requests[0]["messages"] if m["role"]!="system"]==[
            {"role":"assistant","content":text},{"role":"user","content":CHILD}]
        assert "OPENING_TOPIC_DATA=" not in requests[0]["messages"][0]["content"]
    finally:await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("greeted",[False,True])
async def test_verified_name_only_natural_first_address_and_current_greeting(monkeypatch,tmp_path,greeted):
    choose_previous_abrupt(monkeypatch)
    h,_=await setup(monkeypatch,tmp_path,"4-5",warmup=False)
    sid=h.state.session_id
    try:
        h.state.display_name="Рома";h.state.onboarding_name_collected=True
        h.state.dialogue_memory.greeting_exchanged=greeted
        await h.key(6)
        text=h.state.dialogue_memory.pending_spoken_prompt.text
        assert ("Привет" in text) is not greeted and "?" not in text
        assert ("Рома" in text) is not greeted
        assert "Рома" not in json.dumps(h.app.last_canonical_effects,ensure_ascii=False)
        await h.done()
        assert h.app.conversation_contexts[sid].history==[("",text)]
        assert h.state.dialogue_memory.greeting_exchanged
    finally:await h.close()


@pytest.mark.asyncio
async def test_quiet_selection_pickup_plays_one_invitation_no_question_no_extra_ring(monkeypatch,tmp_path):
    choose_previous_abrupt(monkeypatch)
    h=PanelStand(tmp_path,identity=False)
    try:
        install(h)
        requests=wire(monkeypatch,statement(ANSWER))
        await silent_entry(h,identity=False)
        rings=[]
        play_owned=h.app.audio.play_owned
        def observe_ring(handle,*args,**kwargs):
            if handle.response_id in {"RINGTONE","WELCOME_RING"}:
                rings.append(handle)
            return play_owned(handle,*args,**kwargs)
        h.app.audio.play_owned=observe_ring
        await h.key(6)
        assert h.state.mode=="awaiting_handset"
        assert not requests and h.state.dialogue_memory.pending_spoken_prompt is None
        await h.simulator.action({"action":"handset","state":"up"})
        assert h.state.active_audio_id=="RINGTONE"
        await h.done()
        assert h.state.active_audio_id=="DIALOGUE_INTRO"
        text=h.state.dialogue_memory.pending_spoken_prompt.text
        assert "?" not in text and "Привет" in text
        print("QUIET PICKUP",repr(text))
        await drain(h)
        assert h.state.mode=="bear_dialogue" and h.state.active_audio_id is None
        assert len(rings)==1 and rings[0].response_id=="RINGTONE"
        assert h.app.conversation_contexts["stand"].history==[("",text)]
        assert h.state.dialogue_memory.opening_subject is None
        assert (await pcm(h,CHILD,.99))[0]["reason"]=="dialogue_turn"
        assert len(requests)==1
    finally:await h.close()


@pytest.mark.asyncio
async def test_early_child_speech_cancels_unfinished_invitation_and_stale_terminal(monkeypatch,tmp_path):
    choose_previous_abrupt(monkeypatch)
    h,_=await setup(monkeypatch,tmp_path,"6-7",warmup=False)
    sid=h.state.session_id
    requests=wire(monkeypatch,statement(ANSWER))
    try:
        await h.key(6)
        old=dict(h.app._active_audio[sid])
        assert "?" not in h.state.dialogue_memory.pending_spoken_prompt.text
        text=h.state.dialogue_memory.pending_spoken_prompt.text
        h.clock+=1
        assert await hear(h,CHILD)=="dialogue_turn"
        await h.send("AudioCompleted",{**old,"response_id":"DIALOGUE_INTRO"})
        assert h.app.conversation_contexts[sid].history==[(CHILD,ANSWER)]
        assert text not in [m.get("content") for m in requests[0]["messages"] if m["role"]!="system"]
        assert h.state.dialogue_memory.pending_spoken_prompt is None
        assert h.state.dialogue_memory.opening_subject is None
    finally:await h.close()


@pytest.mark.asyncio
async def test_back_reentry_resumes_same_visit_without_new_question(monkeypatch,tmp_path):
    choose_previous_abrupt(monkeypatch)
    h,_=await setup(monkeypatch,tmp_path,"6-7",warmup=False)
    sid=h.state.session_id
    requests=wire(monkeypatch,statement(ANSWER))
    try:
        await h.key(6);await h.done();h.clock+=1
        assert await hear(h,"Я люблю поезда.")=="dialogue_turn"
        assert h.state.dialogue_memory.named_interest is not None
        await h.key(7)
        if h.state.active_audio_id:await h.done()
        await h.key(6)
        text=h.state.dialogue_memory.pending_spoken_prompt.text
        assert "?" not in text and "Привет" not in text
        await h.done()
        assert h.app.conversation_contexts[sid].history[-1]==("",text)
        context=h.app.conversation_contexts[sid]
        # Back is deliberately not permission to retain the full transcript.
        # The existing same-visit verified public-interest context survives.
        assert context.history==[("",text)]
        assert 'VISIT_INTEREST_DATA="поезда"' in context.system_prompt
        assert len(requests)==1 and h.state.dialogue_memory.opening_subject is None
    finally:await h.close()
