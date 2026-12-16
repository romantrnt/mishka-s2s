"""Additional independent controlled PCM cases. Requires Clinical df0c + 1dcfcbd + F."""
from test_voice_goodbye import (
    asyncio, pytest, phone, dialogue, sink, talk, check_farewell, lease, received, stale, GOODBYE
)

pytestmark = pytest.mark.asyncio

from test_home_mixed_help_request import check_request,events as operator_events,op


HELP_PAIRS=["Мишка, пока. Мне нужна помощь.","Мне нужна помощь, Мишка, пока"]


@pytest.mark.parametrize("card",[False,True])
@pytest.mark.parametrize("text",HELP_PAIRS)
@pytest.mark.parametrize("confidence",[.1,.99])
@pytest.mark.parametrize("entry",["direct","queued","pending"])
async def test_true_mixed_help_survives_exit_lease_and_repeated_goodbye(tmp_path,card,text,confidence,entry):
    async with phone(tmp_path,card=card) as (h,tap,edge,adv,_):
        await dialogue(h,tap,edge,adv)
        idx=sink(h)
        assert operator_events(h)==[] and op(h)["alert"] is None
        release,start=asyncio.Event(),asyncio.Event()
        backup=None
        pending=None
        try:
            if entry=="queued":
                await talk(h,"Мишка, пока")
                check_farewell(h,idx)
                backup=lease(h)
                _,_,_,handle,binding=h.seen[0]
                assert h.stand._pcm_owner_current(handle,binding)
            elif entry=="pending":
                tts=h.app.bounded_s2s.tts
                synth=tts.synthesize
                async def hold(*a,**kw):
                    if a[0].startswith("Пока"):
                        start.set()
                        await release.wait()
                    return await synth(*a,**kw)
                tts.synthesize=hold
                pending=asyncio.create_task(talk(h,"Мишка, пока"))
                waiter=asyncio.create_task(start.wait())
                await asyncio.wait([pending,waiter],timeout=3,return_when=asyncio.FIRST_COMPLETED)
                waiter.cancel()
                await asyncio.gather(waiter,return_exceptions=True)
                assert start.is_set() and not received(h)
            result=await asyncio.wait_for(talk(h,text,confidence),4)
            assert result['reason']=='help_requested'
            cursor=check_request(h,"help_requested")
            assert h.state.active_audio_id=="PHRASE_091"
            if pending is not None:
                release.set()
                await asyncio.wait_for(pending,4)
            if backup is not None:
                assert not h.stand._pcm_owner_current(handle,binding)
                await stale(h,backup)
            assert check_request(h,"help_requested")==cursor
            assert received(h)==([GOODBYE] if entry=="queued" else [])
            await talk(h,"Мишка, пока")
            assert check_request(h,"help_requested")==cursor
            assert operator_events(h)==[("alert_opened","help_requested")]
            if lease(h):
                await h.done()
            await talk(h,"Мишка, пока")
            assert check_request(h,"help_requested")==cursor
            assert operator_events(h)==[("alert_opened","help_requested")]
            assert received(h)==([GOODBYE] if entry=="queued" else [])
        finally:
            release.set()
            if pending is not None:
                await asyncio.gather(pending,return_exceptions=True)
