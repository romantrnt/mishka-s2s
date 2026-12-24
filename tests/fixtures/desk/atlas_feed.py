"""Private deterministic browser acceptance; a synthetic load, not device performance."""
import json, math, sys, time
from pathlib import Path

ROOT=Path(__file__).parent
def fixture(elapsed=0,mode='live'):
    now=1798120800.+elapsed
    # Deliberately varied reproducible sequencing to exercise crossing/overlapping spans and missing markers, not claimed stand throughput.
    traces=[]
    for i in range(24):
        ago=4.+(23-i)*4.7;asr=.20+(i%7)*.055;r=asr+.02;token=r+.22+(i*7%13)*.11;v=token+.12+(i*3%7)*.13;t=v+.04+(i*11%9)*.12;f=t+.11+(i*5%8)*.055;e=f+.003
        pts=[ago-j for j in [0,asr,r,token,v,t,f,e]]
        if i%7==3:pts[4]=None
        if i%9==1:pts[5:]=[None]*3
        traces.append(dict(points=pts,outcome='superseded' if i%9==1 else 'completed',active=False))
    events=[]
    for row in traces:
        for i,k in ((0,'speech_end'),(1,'input_completed'),(2,'turn_started'),(3,'token_received'),(5,'tts_started'),(6,'audio_ready'),(7,'playback_started')):
            age=row['points'][i]
            if age is not None and 0<=age<=120:events.append([k,age])
        if row['points'][-1] is not None and row['points'][-1]>.6:
            events.append(['playback_finished',row['points'][-1]-.6])
    ev=sorted(events,key=lambda e:e[1],reverse=True)[-160:]
    act={k:[(0 if i%13 in (0,1,2) else (i*3+j*2)%7 if (i+j*2)%8 in (2,3) else 0) for i in range(40)] for j,k in enumerate(['asr','llm','tts','pcm','play'])}
    d=dict(runtime='physical',mode='dialogue_listening',boot='ready',handset='up',usb={r:dict(observed='present',bound=True) for r in ['audio','hid','lighting','rfid']},hid={'pressed':[6]},led=[int(i in {3,4,10,13,16} if int(elapsed)%5<3 else i in {0,2,11,15}) for i in range(18)],writer={'pending_batches':0,'written_batches':426,'dropped_batches':0,'failed_batches':0},capture=dict(source='AEC input',frames=17847,heartbeat_s=.026,drops=0,rms=.15+.04*math.sin(elapsed),clean_rms=.076+.023*math.sin(elapsed+.2),ref_rms=.043+.014*math.cos(elapsed*1.1)),
       pipeline=dict(routes=traces,recent=ev,counts={'token_received':54,'audio_ready':8,'playback_started':5,'input_completed':3,'tts_started':7,'playback_finished':4},events_window=240,tail=[['input_completed',6.9],['tts_started',3.3],['audio_ready',3.1],['playback_started',3.09],['playback_finished',1.8]],activity=act,trace='last',outcome='completed',gen_tok_s=48.2,gen_tokens=64,tasks={'active_tasks':0,'queued_chunks':0,'queued_bytes':0},optional_ms={'validation':460},times_ms={'asr':310,'ttft':990,'ttfa':285,'host_play':3}))
    if mode=='drop':d['usb']['lighting']=dict(observed='missing_or_unapproved',bound=False)
    if mode=='offline':d=None
    h=dict(cpu=7+4*math.sin(elapsed*.65),used_mib=18544+180*math.cos(elapsed*.2),total_mib=32768,adapters=[dict(vendor=0x10de,g3d=9.7+6*math.sin(elapsed*.3),copy=1.2,compute=None,dedicated_mib=20997+400*math.sin(elapsed*.4),capacity_mib=24576)],interfaces=[dict(id=13,up=True,rx_bps=56231+38101*math.sin(elapsed*1.9),tx_bps=18195+8818*math.cos(elapsed*1.2))]);return dict(seq=int(elapsed*2),now=now,fixture=True,data=d,host=h,host_stamp=elapsed,gpu_busy=28)
if __name__=='__main__':
    print(json.dumps([fixture(i*.5) for i in range(65)]+[fixture(40,'drop'),fixture(41,'offline')]))
