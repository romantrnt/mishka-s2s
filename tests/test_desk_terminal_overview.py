"""Presentation regression of the default integrated overview. No physical I/O."""
import pytest
from scripts.stand_desk import History, view, paint
from scripts.desk_terminal import Grid, scope, Styled


def data():
    return dict(runtime='physical',boot='ready',mode='dialogue_listening',handset='up',
        usb={r:dict(observed='present',bound=True) for r in ('hid','audio','lighting','rfid')},
        hid=dict(status='active',level_source='last_observed_hid',level_status='observed',pressed=[6],cached_pressed=[6],reader_alive=True,read_attempt_age_s=.02,errors=0,raw_presses=3,raw_releases=2),
        writer=dict(ready=True,written_batches=31,pending_batches=0,failed_batches=0,dropped_batches=0,generation=8),
        led=[int(j in (3,4,10)) for j in range(18)],
        capture=dict(rms=.2,clean_rms=.1,ref_rms=None,frames=4,drops=0,heartbeat_s=.01),
        pipeline=dict(times_ms=dict(asr=313,ttft=890,ttfa=320,host_play=20),activity={k:[i%3 for i in range(40)] for k in ('asr','llm','tts','pcm','play')},
                      observed_pairs=4,expected_pairs=4,outcome='completed',gen_tok_s=43.2,
                      tasks=dict(active_tasks=1,queued_chunks=2),tail=[['token_received',.2]],edge='token_received',edge_age_s=.2,events_window=20))


def fixture():
    h=History()
    for seq in range(1,10):
        d=data();d['capture']['rms']=seq/10
        h.update(d,None,float(seq))
        h.add_windows(seq,(float(seq),dict(cpu=seq,used_mib=1024,total_mib=2048,
            adapters=[dict(id='0xa',vendor=0x10de,name='NVIDIA GeForce RTX 4090',capacity_mib=24138,dedicated_mib=10240,g3d=0,compute=None,copy=5),
                      dict(id='0xb',vendor=0x1414,name='Software rasterizer')],
            interfaces=[dict(id=13,up=True,rx_bps=1024,tx_bps=512)])))
    return h


@pytest.mark.parametrize('w,h', [(80,24),(120,30),(120,34),(160,44),(192,56)])
def test_overview_contains_every_important_domain_at_once(w,h):
    frame=view(fixture(),4,w,h,now=9.1)
    plain=paint(frame,False)
    assert len(frame)<h and all(len(line)<=w for _,line in frame)
    for value in ('ONLINE','VOICE','ASR','LLM','TTS','PCM','AUDIO','AEC','REF','DEVICE','LIGHTING','RFID','HOOK','KEY 6','LED COMMANDS','03','17','HOST','RTX 4090','RAM','CPU','CUDA','NET IF 13','EVENTS','Q quit'):
        assert value in plain, value
    assert '4090' in plain and 'Software rasterizer' not in plain
    assert 'CUDA —' in plain and '3D 0%' in plain
    assert '\x1b' not in plain and '\x1b' in paint(frame,True)


@pytest.mark.parametrize('width,height',[(40,15),(60,20),(80,24),(120,34),(160,44)])
def test_overview_stale_clears_live_state_at_every_size(width,height):
    h=fixture(); frame=view(h,4,width,height,now=14)
    out=paint(frame,False)
    assert 'STALE' in out and 'KEY 6' not in out
    h.update(None,'endpoint unavailable',15)
    out=paint(view(h,4,width,height,now=15),False)
    assert 'OFFLINE' in out and 'KEY 6' not in out and '313ms' not in out and '313 ms' not in out
    assert '0/18 known' in out or width<64 or height<22


def test_disconnected_lighting_command_is_not_verified_and_color_changes():
    h=fixture(); d=data(); d['usb']['lighting']=dict(observed='missing_or_unapproved',bound=False)
    h.update(d,None,10)
    frame=view(h,4,160,44,now=10.1)
    out=paint(frame,False)
    assert 'unavailable' in out and 'LED CMD UNVERIFIED' in out and '03/18' in out
    status=next(row for _,row in frame if '× unavailable' in row)
    start=status.index('× unavailable')
    assert all(cl=='alert' for _,cl in status.pairs[start:start+13])
    cmd=next(row for _,row in frame if '█ 03' in row)
    assert cmd.pairs[cmd.index('█ 03')][1]=='warn'
    assert all(isinstance(row,Styled) for _,row in frame)


def test_scope_does_not_invent_samples_or_turn_missing_into_zero():
    g=Grid(8,3);scope(g,0,0,8,3,[0,None,.5,1.0],1)
    last=g.lines()[-1][1]
    assert last[-4]=='·' and last[-3]=='?' and last[-2:]=='██'
    assert all(line[0]==' ' for _,line in g.lines()[:-1])
    assert last[:4]=='····'
    full=g.lines()
    assert full[0][1][-1]=='█'
    assert full[0][1][-2]==' '


def test_fields_cannot_inject_terminal_escapes():
    h=fixture();d=data();d['mode']='test\x1b[31m';d['pipeline']['tail']=[['evil\x1b[2J',.2]]
    h.update(d,None,10)
    out=paint(view(h,4,120,34,now=10),False)
    assert '\x1b' not in out


def test_service_tail_visible_without_switching_and_follow_after_source_gap():
    import time
    h=fixture()
    h.service_log={"state":"live","observed_unix":time.time(),"generation":1,
                   "filtered":13,"skipped_bytes":7,"rotations":0,"rows":[
         {"seq":1,"source_unix":None,"observed_unix":time.time(),"severity":"INFO","message":"Application startup complete."},
         {"seq":2,"source_unix":None,"observed_unix":time.time(),"severity":"WARNING","message":"dialogue_listening_light_failed"},
         {"seq":3,"source_unix":None,"observed_unix":time.time(),"severity":"ERROR","message":"HTTP GET 503"}]}
    for w,num_rows in ((80,24),(120,34),(160,44)):
        rendered=view(h,4,w,num_rows,now=9.1);out=paint(rendered,False)
        assert "SERVICE LOG" in out and "Filtered 13" in out
        assert "HTTP GET 503" in out and "EVENTS" in out and "HOST" in out
        assert "VOICE" in out and "DEVICE" in out
        line=next(s for _,s in rendered if "HTTP GET 503" in s)
        assert line.pairs[line.index("HTTP GET 503")][1]=="alert"
        assert "~" in line
    detail=paint(view(h,5,120,34,now=9.1),False)
    assert "Application startup complete." in detail and "dialogue_listening_light_failed" in detail
    h.service_log["observed_unix"]-=20
    assert "Source stale" in paint(view(h,4,160,44,now=9.1),False)
    assert "HTTP GET 503" not in paint(view(h,4,160,44,now=9.1),False)
    assert "HTTP GET 503" in paint(view(h,4,160,44,now=9.1,paused=True),False)


def test_overview_has_no_decorative_green_data_ink():
    frame=view(fixture(),4,160,44,now=9.1)
    for _,line in frame:
        # White/grey quantitative traces and audio bars; only actual bound
        # and connected statuses may use green. Alert colors remain meaningful.
        if any(label in line for label in ("ASR ","LLM ","IN  ","RAM ","CPU ","VRAM")) and "bound" not in line:
            assert not any(c!=" " and style=="good" for c,style in line.pairs), str(line)


def test_quantity_colors_match_semantics_without_claiming_liveness():
    from scripts.desk_terminal import COLORS
    frame=view(fixture(),4,160,44,now=9.1)
    styles={style for _,row in frame for ch,style in row.pairs if ch!=' '}
    assert {'cpu','ram','gpu','vram','rx','tx','audio','asr','llm','tts','pcm','hid','led'} <= styles
    assert len({COLORS[k] for k in ('cpu','ram','gpu','vram','rx','tx','audio','asr','tts','pcm','hid','led')})==12
    assert all(COLORS[k]!=COLORS['good'] for k in ('cpu','ram','gpu','vram','rx','tx','audio','led'))
    stale=view(fixture(),4,160,44,now=20)
    assert 'STALE' in paint(stale,False) and 'KEY 6' not in paint(stale,False)


def test_last_provider_report_and_transport_are_present_only_when_known():
    h=fixture(); d=data(); d['pipeline']['llm']={'prompt_tokens':184,'prompt_ms':12.1,'prompt_tok_s':15206.0,'generated_tokens':64,'decode_ms':1390.0,'decode_tok_s':46.0,'load_ms':2.0,'total_ms':1404.1}
    h.update(d,None,10);h.fast_state='realtime'
    out=paint(view(h,4,192,56,now=10.1),False)
    assert 'Realtime link' in out and 'Last 43.2 tok/s' in out and 'Provider last completion' in out and 'Prefill 184t 12.1ms' in out and 'Decode 64t 1390.0ms' in out
    for w,n in ((80,24),(120,34),(160,44),(192,56)):
        frame=view(h,4,w,n,now=10.1)
        assert all(len(line)<=w for _,line in frame)
    h.fast_state='slow fallback'
    assert 'Slow fallback' in paint(view(h,4,120,34,now=10.1),False)
    out=paint(view(h,4,192,56,now=20),False)
    assert 'STALE' in out and 'Realtime link' not in out and 'Slow fallback' not in out and 'Prefill 184t' not in out


def test_tiny_terminal_preserves_missing_and_partial_led_counts():
    h=History();d=data();d['led']=[None]*18;h.update(d,None,10)
    out=paint(view(h,4,50,11,now=10.1),False)
    assert 'LED 0/18 known' in out
    d['led']=[1,0]+[None]*16;h.update(d,None,11)
    assert 'LED 2/18 known' in paint(view(h,4,50,11,now=11.1),False)
    d['led']=[0]*18;h.update(d,None,12)
    assert 'LED 0/18' in paint(view(h,4,50,11,now=12.1),False)
