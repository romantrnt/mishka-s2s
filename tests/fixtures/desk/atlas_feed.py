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
    d=dict(runtime='physical',uptime_s=68400.,playback_stream={'age_s':2.8,'stream_started':1,'chunks_written':7,'underflow_writes':0,'pcm_written_samples':54000,'device_written_samples':54000,'actual_latency_ms':7.2,'io_write_max_ms':3.5,'producer_wait_max_ms':24,'sample_rate_hz':24000,'completed':1,'stream_elapsed_ms':4200,'requested_latency_ms':10,'io_dispatch_max_ms':2,'io_operation_max_ms':3,'io_resume_max_ms':1},usb_host_recovery={'state':'idle','attempt':1,'retry_in_s':0},mode='dialogue_listening',boot='ready',handset='up',usb={r:dict(observed='present',bound=True,fresh=True,age_s=.1) for r in ['audio','hid','lighting','rfid']},hid={'pressed':[6],'cached_pressed':[6],'level_status':'observed','reader_alive':True,'read_attempt_age_s':.02},led=[int(i in {3,4,10,13,16} if int(elapsed)%5<3 else i in {0,2,11,15}) for i in range(18)],writer={'ready':True,'pending_batches':0,'written_batches':426,'dropped_batches':0,'failed_batches':0},capture=dict(source='AEC input',frames=17847,heartbeat_s=.026,drops=0,rms=.15+.04*math.sin(elapsed),clean_rms=.076+.023*math.sin(elapsed+.2),ref_rms=.043+.014*math.cos(elapsed*1.1)),
       pipeline=dict(routes=traces,recent=ev,counts={'token_received':54,'audio_ready':8,'playback_started':5,'input_completed':3,'tts_started':7,'playback_finished':4},events_window=240,tail=[['input_completed',6.9],['tts_started',3.3],['audio_ready',3.1],['playback_started',3.09],['playback_finished',1.8]],activity=act,trace='last',outcome='completed',gen_tok_s=48.2,gen_tokens=64,llm={'prompt_tokens':482,'prompt_ms':220,'prompt_tok_s':2190.9,'generated_tokens':64,'decode_ms':1327.8,'decode_tok_s':48.2,'load_ms':38.0,'total_ms':1600.0},tasks={'active_tasks':0,'queued_chunks':0,'queued_bytes':0},optional_ms={'validation':460,'asr_queue':12,'asr_compute':298,'input_safety':44,'dispatch':15,'token':975,'terminal':580},times_ms={'asr':310,'ttft':990,'ttfa':285,'host_play':3}))
    if mode=='drop':d['usb']['lighting']=dict(observed='missing_or_unapproved',bound=False)
    if mode=='offline':d=None
    h=dict(cpu=7+4*math.sin(elapsed*.65),used_mib=18544+180*math.cos(elapsed*.2),total_mib=32768,adapters=[dict(vendor=0x10de,g3d=9.7+6*math.sin(elapsed*.3),copy=1.2,compute=None,dedicated_mib=20997+400*math.sin(elapsed*.4),capacity_mib=24576)],interfaces=[dict(id=13,up=True,rx_bps=56231+38101*math.sin(elapsed*1.9),tx_bps=18195+8818*math.cos(elapsed*1.2))]);log_rows=[{'seq':i+1,'source_unix':now-20+i*1.1 if i%3==0 else None,'observed_unix':now-20+i*1.1,'severity':'WARNING' if i in (5,8) else 'INFO','message':msg} for i,msg in enumerate(['application startup','service startup complete','audio role attached','HID role attached','lighting transport ready','reader not available','HTTP GET 200','speech_end source=audio samples=24000','dialogue_listening_light_failed','token_received token_index=17 chars=4','playback completed'])];return dict(seq=int(elapsed*2),now=now,fixture=True,data=d,host=h,host_stamp=elapsed,gpu_busy=28,service_log={'state':'live','observed_unix':now,'generation':1,'filtered':3,'skipped_bytes':0,'rotations':0,'rows':log_rows})
if __name__=='__main__':
    print(json.dumps([fixture(i*.5) for i in range(65)]+[fixture(40,'drop'),fixture(41,'offline')]))
