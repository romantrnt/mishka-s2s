"""Full-screen read-only terminal overview. Only consumes the desk's bounded samples."""
from __future__ import annotations

import datetime as dt
from itertools import groupby
import math
import textwrap
import time

UNKNOWN = '—'
COLORS = {'base':'38;5;252','quiet':'38;5;246','rule':'38;5;240','heading':'1;38;5;253',
          'good':'38;5;114','lit':'1;38;5;255','graph':'38;5;250','alert':'1;38;5;203','warn':'38;5;222',
          'strong':'1;38;5;255','dim':'38;5;244',
          # Same category semantics as the visual observer (256-color fallbacks).
          'cpu':'38;5;81','ram':'38;5;150','gpu':'38;5;141','vram':'38;5;176',
          'rx':'38;5;75','tx':'38;5;179','asr':'38;5;80','llm':'38;5;141',
          'tts':'38;5;175','pcm':'38;5;111','play':'38;5;111',
          'audio':'38;5;115','ref':'38;5;251','hid':'38;5;180','led':'38;5;151'}
STAGES = (('asr','ASR','asr'), ('llm','LLM','llm'), ('tts','TTS','tts'),
          ('pcm','PCM','pcm'), ('play','OUT','play'))
ROLE_NAMES = ('hid','audio','lighting','rfid')
CAP_NAMES = ('7D','7F','6D','6F','6B','6C','5F','5D','4D','4F','3F','3D',
             '2D','2F','1F','1D','7C','7W')
KEYS = {1:(14,15),2:(12,13),3:(10,11),4:(8,9),5:(6,7),6:(2,3,4,5),7:(0,1,16,17)}
GRAD = '▁▂▃▄▅▆▇█'


def finite(v):
    return type(v) in (float,int) and math.isfinite(v) and v >= 0


def safe(v):
    if v is None:
        return UNKNOWN
    return ''.join(c for c in str(v) if c.isascii() and c.isprintable())[:100] or UNKNOWN


def nice(v):
    return safe(v).replace('_',' ')


def q(v,unit='',digits=0):
    return f'{v:.{digits}f}{unit}' if finite(v) else UNKNOWN


def db(v):
    return max(-72., 20*math.log10(max(1.e-12,v))) if finite(v) else None


def meter(v,w):
    if not finite(v):
        return '·'*max(0,w)
    n=round(min(1.,v)*max(0,w))
    return '█'*n+'░'*(max(0,w)-n)


def scope(g,x,y,w,h,values,maximum=1,cl='graph'):
    """One column for each sampled datum; no invented history."""
    if w<1 or h<1:
        return
    seq=list(values)[-w:]
    off=w-len(seq)
    for row in range(h):
        for col in range(w):
            if col<off:
                ch='·' if row==h-1 else ' '
                color='rule'
            else:
                value=seq[col-off]
                if not finite(value):
                    ch='?' if row==h-1 else ' '
                    color='dim'
                else:
                    v=max(0.,min(1.,value/maximum))*h-(h-1-row)
                    ch=('·' if row==h-1 else ' ') if v<=0 else GRAD[min(7,max(0,int(v*8)-1))]
                    color=cl
            g.put(x+col,y+row,ch,color,1)


def series(values,w,maximum=1):
    if w<1:
        return ''
    seq=list(values)[-w:]
    return ' '*max(0,w-len(seq))+''.join('·' if not finite(v) else
             GRAD[min(7,int(7*min(1,v/maximum)))] for v in seq)


class Styled(str):
    """Plain text is still a str; paint() may optionally emit exact style runs."""
    def __new__(cls, pairs):
        obj=super().__new__(cls,''.join(c for c,_ in pairs))
        obj.pairs=tuple(pairs)
        return obj

    def ansi(self):
        return ''.join('\033['+COLORS[k]+'m'+''.join(c for c,_ in group)+'\033[0m'
                       for k,group in groupby(self.pairs,key=lambda p:p[1]))


class Grid:
    def __init__(self,w,h):
        self.w,self.h=w,h
        self.cells=[[(' ','base') for _ in range(w)] for _ in range(h)]

    def put(self,x,y,s,style='base',limit=None):
        if not 0<=y<self.h:
            return
        maxw=self.w-x if limit is None else min(limit,self.w-x)
        for i,c in enumerate(s[:max(0,maxw)]):
            if 0<=x+i<self.w:
                self.cells[y][x+i]=(c,style)

    def bar(self,x,y,w,value,active='graph'):
        if w<1:
            return
        if not finite(value):
            self.put(x,y,'·'*w,'dim',w)
            return
        n=round(min(1.,value)*w)
        self.put(x,y,'█'*n,active,n)
        self.put(x+n,y,'░'*(w-n),'rule',w-n)

    def marker(self,x,y,w,title,extra=''):
        title=' '+title+' '
        self.put(x,y,'─'*w,'rule',w)
        self.put(x,y,title,'heading',w)
        if extra and len(extra)<w-len(title)-1:
            self.put(x+w-len(extra)-1,y,extra,'quiet',len(extra))

    def row(self,x,y,w,label,val,style='base'):
        # The value gets priority: never truncate the disconnected/unknown state.
        val=str(val)
        field=max(0,w-len(val)-1)
        self.put(x,y,label,'quiet',field)
        self.put(x+max(0,w-len(val)),y,val,style,w)

    def lines(self):
        return [('body',Styled(r)) for r in self.cells]


def _compact_host(g,x,y,w,h,history,host,now):
    g.marker(x,y,w,'HOST')
    live=history.windows is not None and 0<=now-history.windows[0]<=12
    if not live:
        hint='Windows stale' if history.windows else 'Windows unavailable'
        g.put(x+1,y+1,hint,'warn',w-2)
        g.put(x+1,y+2,'Terminal host', 'heading', w-2)
        # Terminal-host readout is not attributed to the stand through a tunnel.
        chunks=safe(host).split('    ')
        for i,s in enumerate(chunks[:max(1,h-3)],3):
            g.put(x+1,y+i,s,'quiet',w-2)
        return
    stamp,d=history.windows
    wide=w>=70 and h>=12
    a=x+1; rw=w-2
    entire=rw
    g.row(a,y+1,rw,'Windows',q(now-stamp,'s',1), 'good')
    if wide: rw=max(38,int(entire*.58))
    cpu=d.get('cpu'); ram=d.get('used_mib'); cap=d.get('total_mib')
    ramok=finite(ram) and finite(cap) and cap>0
    gpu=[p for p in d.get('adapters',[]) if p.get('vendor')!=0x1414]
    # NVIDIA and discrete adapters before integrated adapters; no sums across engines.
    gpu.sort(key=lambda i:(i.get('vendor')!=0x10de,-(i.get('capacity_mib') or 0)))
    nics=[n for n in d.get('interfaces',[]) if type(n.get('id')) is int]
    links=[n for n in nics if n.get('up') is True]
    def usage(y,label,val,total,formatted,category):
        g.put(a,y,label,category,10)
        right=rw-11
        if right>21:
            n=max(1,right-len(formatted)-2)
            v=val/total if finite(val) and finite(total) and total>0 else None
            g.bar(a+10,y,n,v,category)
        g.put(a+rw-len(formatted),y,formatted,'strong' if finite(val) else 'dim',rw)
    usage(y+2,'CPU',cpu,100,q(cpu,'%'),'cpu')
    ram_text=(f'{ram/1024:.1f}/{cap/1024:.1f} GiB' if ramok else UNKNOWN)
    usage(y+3,'RAM',ram,cap,ram_text,'ram')
    current=gpu[0] if gpu else {}
    if current:
        model=safe(current.get('name') or 'GPU').replace('NVIDIA GeForce ','').replace(' NVIDIA','')
        used,total=current.get('dedicated_mib'),current.get('capacity_mib')
        mem=(f'{used/1024:.1f}/{total/1024:.1f} GiB' if finite(used) and finite(total) and total>0 else UNKNOWN)
        g.row(a,y+4,rw,model,mem,'vram' if mem!=UNKNOWN else 'dim')
        if h>=7:
            g.put(a,y+5,'3D '+q(current.get('g3d'),'%')+'   CUDA '+q(current.get('compute'),'%')+'   COPY '+q(current.get('copy'),'%'),'gpu',rw)
    else:
        g.put(a,y+4,'GPU counters unavailable','dim',rw)
    if h>=13 and gpu and not wide:
        # Keep independent trajectories for each WDDM counter, not a fictional total.
        line=min(28,max(6,rw-15))
        for j,key in enumerate(('g3d','compute','copy','dedicated_mib')):
            cap=current.get('capacity_mib') if key=='dedicated_mib' else 100
            g.put(a,y+6+j,{'g3d':'3D','compute':'CUDA','copy':'COPY','dedicated_mib':'VRAM'}[key],'quiet',6)
            g.put(a+6,y+6+j,series(history.graphs.get((safe(current.get('id')),key),()),line,cap if finite(cap) and cap>0 else 1),('vram' if key=='dedicated_mib' else 'gpu') if cap else 'dim',line)
        secondary=gpu[1:]
        if secondary and h>=15:
            other=secondary[0]
            g.put(a,y+10,safe(other.get('name') or 'GPU 2')+'  3D '+q(other.get('g3d'),'%')+'  CUDA '+q(other.get('compute'),'%'),'quiet',rw)
    if links:
        n=links[0]
        def rate(k):
            v=n.get(k)
            return q(v/1024,'',1) if finite(v) else UNKNOWN
        g.row(a,y+h-2,rw,'NET IF '+str(n['id']),f'↑{rate("tx_bps")} ↓{rate("rx_bps")} KiB/s','graph')
        if h>=10:
            nh=[history.graphs.get((str(n['id']),k),()) for k in ('rx_bps','tx_bps')]
            peak=max((v for a in nh for v in a if finite(v)),default=1) or 1
            half=max(2,(rw-11)//2)
            g.put(a,y+h-1,'RX '+series(nh[0],half,peak),'rx',half+3)
            g.put(a+half+4,y+h-1,'TX '+series(nh[1],half,peak),'tx',half+3)
    else:
        g.put(a,y+h-2,'NET '+('no link' if nics else 'unknown'),'warn' if nics else 'dim',rw)
    if wide:
        px=a+rw+2; pw=entire-rw-2
        for yy in range(y+2,y+h-1): g.put(px-1,yy,'│','rule',1)
        g.put(px,y+2,'CPU   0–100%', 'cpu', pw)
        scope(g,px,y+3,pw,2,history.graphs.get(('host','cpu'),()),100,'cpu')
        g.put(px,y+5,'RAM', 'ram', pw)
        scope(g,px,y+6,pw,2,history.graphs.get(('host','ram'),()),cap if finite(cap) and cap>0 else 1,'ram')
        if current:
            aid=safe(current.get('id'))
            g.put(px,y+8,'VRAM', 'vram', pw)
            total=current.get('capacity_mib')
            scope(g,px,y+9,pw,min(2,h-10),history.graphs.get((aid,'dedicated_mib'),()),total if finite(total) and total>0 else 1,'vram')
        if h>=13 and len(gpu)>1:
            extra=gpu[1]
            g.put(a,y+7,nice(extra.get('name')),'heading',rw)
            g.put(a,y+8,'3D '+q(extra.get('g3d'),'%')+'   CUDA '+q(extra.get('compute'),'%')+'   COPY '+q(extra.get('copy'),'%'),'quiet',rw)
        if h>=12 and host:
            g.put(a,y+h-4,'Local '+safe(host),'quiet',rw)
        if current and h>=14:
            for i,k in enumerate(('g3d','compute','copy')):
                g.put(px,y+11+i,('3D','CUDA','COPY')[i],'quiet',6)
                g.put(px+6,y+11+i,series(history.graphs.get((safe(current.get('id')),k),()),pw-6,100),'gpu',pw-6)


RAW_HID_STATES=('waiting_control','control_onhook_waiting_raw_interrupt','waiting_raw_onhook','raw_onhook_ready','actual_first_lift','admitted_raw_owner','fenced')
RAW_OWNER_OBSERVATION_MAX=.25  # actual raw-owner poll-gap bound, not packet liveness

def raw_transport_view(hid,elapsed=0.,*,stale=False):
    x=hid.get('raw_transport') if isinstance(hid,dict) else None
    if not isinstance(x,dict):return None
    state=x.get('state') if x.get('state') in RAW_HID_STATES else None
    raw={'state':state,**{k:x[k] if type(x.get(k)) is bool else None for k in ('owner_current','control_onhook_verified','interrupt_verified','standby_armed')}}
    for k in ('report_count','semantic_event_count'):
        v=x.get(k);raw[k]=v if type(v) is int and 0<=v<2**53 else None
    raw['last_report_age_s']=x['last_report_age_s']+(elapsed if finite(elapsed) else 0) if type(x.get('last_report_age_s')) in (int,float) and 0<=x['last_report_age_s']<=10**15 and finite(x['last_report_age_s']) else None
    raw['stale']=bool(stale or x.get('stale') is True or not finite(elapsed) or elapsed>RAW_OWNER_OBSERVATION_MAX)
    if raw['report_count']==0:raw['last_report_age_s']=None
    if state is None or raw['stale']:
        for k in ('owner_current','control_onhook_verified','interrupt_verified','standby_armed'):raw[k]=None
    if raw['owner_current'] is not True or state=='fenced':
        for k in ('control_onhook_verified','interrupt_verified','standby_armed'):
            if raw[k] is True:raw[k]=None
    if raw['report_count']==0 or state in ('waiting_control','control_onhook_waiting_raw_interrupt'):
        if raw['interrupt_verified'] is True:raw['interrupt_verified']=None
    return raw

def raw_transport_current(raw):
    return not raw or (raw['state']=='admitted_raw_owner' and raw['owner_current'] is True and raw['interrupt_verified'] is True and not raw['stale'])

def raw_transport_readout(hid):
    x=raw_transport_view(hid)
    if x is None:return None
    color='warn';s=x['state']
    if x['stale']:label='RAW last fenced stale' if s=='fenced' else 'RAW sample stale'
    elif s=='fenced':label='RAW fenced';color='alert'
    elif hid.get('level_status')=='fault_cached':label='RAW input fault';color='alert'
    elif x['owner_current'] is not True:label='RAW owner unverified'
    elif s=='control_onhook_waiting_raw_interrupt' and x['control_onhook_verified'] is True:
        label='RAW ARMED IRQ wait' if x['standby_armed'] is True else 'RAW CTRL IRQ wait'
    elif s=='admitted_raw_owner' and x['interrupt_verified'] is True:label='RAW IRQ verified';color='quiet'
    elif s=='raw_onhook_ready' and x['interrupt_verified'] is True:label='RAW onhook rpt pending'
    elif s=='actual_first_lift' and x['interrupt_verified'] is True:label='RAW lift rpt pending'
    elif s=='waiting_raw_onhook':label='RAW IRQ wait onhook' if x['interrupt_verified'] is True else 'RAW wait onhook'
    elif s=='waiting_control':label='RAW wait control'
    else:label='RAW observation unknown'
    def truth(v):return 'yes' if v is True else 'no' if v is False else UNKNOWN
    summary=('last ' if x['stale'] else '')+'rpt '+q(x['report_count'])+' sem '+q(x['semantic_event_count'])+' '+q(x['last_report_age_s'],'s',1)
    detail='owner '+truth(x['owner_current'])+'  ctrl onhook baseline '+truth(x['control_onhook_verified'])+'  IRQ '+truth(x['interrupt_verified'])+'  standby armed '+truth(x['standby_armed'])
    return label,color,summary,detail

def hid_levels(hid):
    def keys(values):
        if not isinstance(values,list) or len(values)>7 or any(type(v) is not int or not 1<=v<=7 for v in values):return UNKNOWN
        return ' '.join(str(v) for v in values) or 'none'
    status=hid.get('level_status')
    # Legacy samples have no reader-age evidence; show the list as history.
    old=status is None
    if (raw_transport_current(raw_transport_view(hid)) and status=='observed' and hid.get('reader_alive') is True
            and finite(hid.get('read_attempt_age_s')) and hid['read_attempt_age_s']<=1.
            and keys(hid.get('pressed'))!=UNKNOWN):
        raw=raw_transport_readout(hid)
        return 'KEY '+keys(hid['pressed'])+' (obs)', raw[0] if raw else 'HID observed', raw[1] if raw else 'quiet'
    cache=keys(hid.get('pressed') if old else hid.get('cached_pressed'))
    label={'fault_cached':'HID FAULT','reader_stale':'HID STALLED','unavailable':'HID unknown'}.get(status,'HID unverified')
    raw=raw_transport_readout(hid)
    return 'KEY ?'+(' last '+cache if cache!=UNKNOWN else ''),raw[0] if raw else label,raw[1] if raw else 'alert' if status=='fault_cached' else 'warn'


def identity_view(d):
    x=d.get('identity')
    x=x if isinstance(x,dict) else {}
    provider=x.get('provider') if x.get('provider') in ('max_json','guest_only') else None
    return {'provider':provider,**{k:x[k] if provider is not None and type(x.get(k)) is bool else None
        for k in ('identity_ready','reader_ready','production_ready','synthetic')}}


def identity_badge(d):
    x=identity_view(d)
    if x['provider']=='guest_only':return 'guest only'
    mark=lambda v:'✓' if v is True else '×' if v is False else '?'
    return 'ID'+mark(x['identity_ready'])+' R'+mark(x['reader_ready'])+' P'+mark(x['production_ready'])+(' SIM' if x['synthetic'] is True else '')


def identity_detail(d):
    x=identity_view(d);truth=lambda v:'ready' if v is True else 'not ready' if v is False else 'unknown'
    if x['provider']=='guest_only':return 'guest_only · RFID optional (configured guest profile)'
    return (x['provider'] or 'provider unknown')+'  identity '+truth(x['identity_ready'])+'  reader '+truth(x['reader_ready'])+'  ID production '+truth(x['production_ready'])+('  synthetic' if x['synthetic'] is True else '  provenance unknown' if x['synthetic'] is None else '')


def rebase_pipeline_ages(original,elapsed,*,event_rows_only=False):
    """Relative ages belong to the producer sample, never the receipt time."""
    if not isinstance(original,dict):return {}
    p=dict(original)
    def age(v):return v+elapsed if finite(v) and finite(elapsed) else None
    if not event_rows_only:
        for k in ('edge_age_s','trace_age_s'):
            if k in p:p[k]=age(p[k])
        if isinstance(p.get('boundary_ages_s'),dict):
            p['boundary_ages_s']={k:age(v) for k,v in p['boundary_ages_s'].items()}
    for k in ('tail','recent'):
        if isinstance(p.get(k),list):
            # An unknown source offset cannot make an old archive event new.
            p[k]=[type(item)((item[0],age(item[1]))) for item in p[k] if isinstance(item,(list,tuple)) and len(item)==2 and isinstance(item[0],str)]
    return p


def age_current_observations(d,elapsed):
    """Age current evidence at render time; never modify a retained sample."""
    if not finite(elapsed) or d.get('hardwareAwaiting') is True:return d
    def age(v):return v+elapsed if finite(v) else None
    if elapsed>6.5:
        raw=raw_transport_view(d.get('hid'),elapsed,stale=True)
        return {**d,'hardwareAwaiting':True,'boot':None,'mode':None,'handset':None,
                'usb':{r:{**v,'fresh':False,'bound':None,'age_s':age(v.get('age_s'))} for r,v in (d.get('usb') or {}).items() if isinstance(v,dict)},
                'hid':{'level_status':'unavailable','pressed':None,'cached_pressed':None,'reader_alive':None,**({'raw_transport':raw} if raw else {})},
                'writer':{'ready':None},'capture':{},'led':None,'usb_host_recovery':{},'identity':identity_view({})}
    usb={}
    for role,original in (d.get('usb') or {}).items():
        if not isinstance(original,dict):continue
        row=dict(original);row['age_s']=age(row.get('age_s'))
        row['fresh']=row.get('fresh') is True and row['age_s'] is not None and row['age_s']<=12.
        if not row['fresh']:row['bound']=None
        usb[role]=row
    hid=dict(d.get('hid') or {});hid['read_attempt_age_s']=age(hid.get('read_attempt_age_s'))
    raw=raw_transport_view(hid,elapsed)
    if raw:hid['raw_transport']=raw
    if isinstance(hid.get('last_raw_edge'),dict):
        edge=dict(hid['last_raw_edge']);edge['age_s']=age(edge.get('age_s'));hid['last_raw_edge']=edge
    keys,_,_=hid_levels(hid)
    physical=d.get('runtime')=='physical'
    if hid.get('level_status')=='observed' and ('(obs)' not in keys or physical and usb.get('hid',{}).get('bound') is not True):
        read=hid.get('read_attempt_age_s')
        hid['level_status']='reader_stale' if hid.get('reader_alive') is True and finite(read) and read>1 else 'unavailable'
        hid['pressed']=None
    writer=dict(d.get('writer') or {})
    if usb.get('lighting',{}).get('bound') is not True:writer['ready']=None
    capture=dict(d.get('capture') or {});capture['heartbeat_s']=age(capture.get('heartbeat_s'))
    if physical and (usb.get('audio',{}).get('bound') is not True or capture['heartbeat_s'] is None or capture['heartbeat_s']>=2):
        for k in ('rms','clean_rms','ref_rms','source'):capture[k]=None
    recovery=dict(d.get('usb_host_recovery') or {})
    attention=recovery.get('attention')
    if isinstance(attention,dict):
        recovery['attention']={r:{**v,'age_s':age(v.get('age_s'))} for r,v in attention.items() if isinstance(v,dict)}
    return {**d,'identity':identity_view(d),'usb':usb,'hid':hid,'writer':writer,'capture':capture,'usb_host_recovery':recovery,
            'handset':None if physical and hid.get('level_status')!='observed' else d.get('handset')}


def hid_reader(hid):
    v=hid.get('reader_alive');alive='alive' if v is True else 'dead' if v is False else UNKNOWN
    return 'reader '+alive+'  read '+q(hid.get('read_attempt_age_s'),'s',1)


def hid_edge(hid):
    edge=hid.get('last_raw_edge')
    if not isinstance(edge,dict):return 'last raw '+UNKNOWN
    marker=edge.get('control')
    if marker=='button' and type(edge.get('button_id')) is int and 1<=edge['button_id']<=7:
        marker='key '+str(edge['button_id'])
    elif marker!='handset':return 'last raw '+UNKNOWN
    kind=edge.get('kind')
    if kind not in ('press','release','repeat'):return 'last raw '+UNKNOWN
    return 'last raw '+marker+' '+kind+' '+q(edge.get('age_s'),'s',1)


def recovery_attention(recovery):
    reason_labels={'host_attached_guest_missing':'host attached / guest missing',
                   'approved_role_unrecovered':'approved role still missing',
                   'ambiguous_role_identity':'identity ambiguous',
                   'unshared_role':'role not shared',
                   'host_status_unavailable':'host status unavailable'}
    attention=recovery.get('attention')
    if not isinstance(attention,dict):return []
    rows=[]
    for role in ROLE_NAMES:
        item=attention.get(role)
        if not isinstance(item,dict):continue
        reason,count,required,elapsed=(item.get(k) for k in ('reason','consecutive','required','age_s'))
        if (not isinstance(reason,str) or reason not in reason_labels or type(count) is not int
                or not 3<=count<2**31 or required is not (role!='rfid') or not finite(elapsed) or elapsed>1e15):
            continue
        rows.append((role.upper(),('required attach role' if required else 'non-core attach role')+' · '+reason_labels[reason]+' · '+str(count)+' obs · '+q(elapsed,'s',1)))
    return rows


def _device(g,x,y,w,h,d):
    roles=d.get('usb') or {}
    hid=d.get('hid') or {}
    recovery=d.get('usb_host_recovery') or {}
    attention=recovery_attention(recovery)
    attention_by_role=dict(attention)
    title='ATTN '+attention[0][0] if len(attention)==1 else 'ATTN '+str(len(attention))+' roles' if attention else nice(d.get('boot')).upper()
    if attention and recovery.get('state') in ('retry','checking'):
        retry=title+'  '+nice(recovery.get('state'))+' '+q(recovery.get('attempt'))+'/'+q(recovery.get('retry_in_s'),'s')
        if len(retry)<w-10:title=retry
    g.marker(x,y,w,'DEVICE',title)
    if attention and len(title)<w-10:g.put(x+w-len(title)-1,y,title,'warn',len(title))
    a=x+1; rw=w-2
    # At wider scales the layout mirrors the physical dial while preserving
    # independent command channels and their transport status.
    identity=identity_view(d);provider=identity['provider'];rfid_required=provider=='max_json'
    raw=raw_transport_readout(hid);raw_view=raw_transport_view(hid)
    paw = h>=13 and rw>=42 and not attention and hid.get('level_status')=='observed' and provider=='guest_only' and raw is None
    rolew=rw-21 if paw else rw
    for i,r in enumerate(ROLE_NAMES):
        rd=roles.get(r) or {}; detected=rd.get('observed'); bind=rd.get('bound')
        if rd.get('fresh') is False: status,cl=('△ stale '+q(rd.get('age_s'),'s',0),'warn') if finite(rd.get('age_s')) else ('? unknown','dim')
        elif detected=='present' and bind is True:
            if r=='hid' and raw and not raw_transport_current(raw_view):
                status='● bound · input '+('fenced' if raw_view['state']=='fenced' and not raw_view['stale'] else 'unknown' if raw_view['owner_current'] is not True else 'pending')
                cl='alert' if raw_view['state']=='fenced' and not raw_view['stale'] else 'warn'
            else:status,cl='● bound','good'
        elif detected in ('missing_or_unapproved','missing'): status,cl='× unavailable','warn' if r=='rfid' and not rfid_required else 'alert'
        elif detected=='present' and bind is False: status,cl='△ unbound','warn'
        elif detected is None: status,cl='? unknown','dim'
        else: status,cl=nice(detected),'warn'
        if r.upper() in attention_by_role and cl not in ('good','dim') and rd.get('fresh') is not False:
            detail=(recovery.get('attention') or {}).get(r,{})
            reason=detail.get('reason')
            short={'host_attached_guest_missing':'host only / guest missing','approved_role_unrecovered':'still missing','ambiguous_role_identity':'identity ambiguous','unshared_role':'not shared','host_status_unavailable':'host status unknown'}.get(reason)
            if short and len(short)+2<=max(0,rolew-10):status='! '+short;cl='warn' if r=='rfid' and not rfid_required else 'alert'
        role_label=r.upper()
        if r=='rfid':
            role_label+=(' req' if rfid_required else ' opt' if provider=='guest_only' else ' ?')
            badge=identity_badge(d)
            if provider!='guest_only' and len(status)+2+len(badge)<=max(0,rolew-10):status+='  '+badge
        g.put(a,y+1+i,role_label,{'hid':'hid','audio':'audio','lighting':'led','rfid':'hid'}[r],9)
        g.put(a+10,y+1+i,status,cl,max(0,rolew-10))
    keyline,hid_status,hid_style=hid_levels(hid)
    hook={'up':'↑ UP','down':'↓ DOWN'}.get(d.get('handset'),UNKNOWN)
    g.put(a,y+5,keyline+'  HOOK '+hook,hid_style,rolew)
    if raw:
        g.put(a,y+6,raw[0]+' '+raw[2],raw[1],rolew)
    elif recovery.get('state') in ('retry','checking') and hid.get('level_status')=='observed':
        g.put(a,y+6,f'USB {safe(recovery.get("state"))} {q(recovery.get("attempt"))}  {q(recovery.get("retry_in_s"),"s",1)}','warn',rw)
    else:
        g.put(a,y+6,hid_status+'  '+hid_reader(hid),hid_style,rolew)
    writer=d.get('writer') or {}; led=d.get('led')
    cells=[v if type(v) is int and v in (0,1) else None for v in led[:18]] if isinstance(led,list) else []
    cells=(cells+[None]*18)[:18]
    role=roles.get('lighting') or {}
    bound=role.get('observed')=='present' and role.get('bound') is True and role.get('fresh') is not False and writer.get('ready') is True
    known=sum(v in (0,1) for v in cells)
    on=sum(v==1 for v in cells)
    def led_cl(v):
        return ('led' if v==1 else 'quiet') if bound else 'warn' if v==1 else 'dim'
    if paw:
        ox=x+w-18
        # The receiver and the paw are spatial mnemonics, not invented hardware reads.
        g.put(ox,y+1,'╭────────────╮','quiet' if hook!=UNKNOWN else 'dim',18)
        g.put(ox,y+2,'╰──╮      ╭──╯','quiet',18)
        for key,dx,dy in ((3,7,3),(2,3,4),(4,11,4),(5,13,5),(1,0,6),(6,5,6),(7,9,6)):
            values=[cells[j] for j in KEYS[key]]
            flag=1 if 1 in values else 0 if all(v==0 for v in values) else None
            glyph= ('['+str(key)+']') if flag is not None else '·'+str(key)+'·'
            cl=led_cl(flag) if flag is not None else 'dim'
            g.put(ox+dx,y+dy,glyph,cl,3)
    g.marker(x,y+7,w,'LED COMMANDS' if bound else 'LED CMD UNVERIFIED',f'{on:02}/18' if known==18 else f'{known}/18 known')
    if h>=16:
        g.put(a,y+8,'UART bound' if bound else 'UART unverified', 'good' if bound else 'warn',rw)
        start=y+9
    else:
        start=y+8
    stride=6
    cw=rw//stride
    for i,v in enumerate(cells):
        ch='?' if v is None else '█' if v==1 else '·'
        g.put(a+(i%stride)*cw,start+i//stride,f'{ch} {i:02}'+(f' {CAP_NAMES[i]}' if cw>=8 else ''),led_cl(v),cw)
    if h>=16:
        if rw>=36:
            g.put(a,y+12,'D digit  F fill  B bear  W weather  C comp.','quiet',rw)
        g.bar(a,y+13,max(1,rw-13),on/18 if known==18 else None,'led' if bound else 'warn')
        g.put(a+max(0,rw-12),y+13,q(on)+' on cmd' if known==18 else 'Unknown','quiet',12)
    if h>=20:
        g.marker(x,y+15,w,'INPUT & OUTPUT')
        g.put(a,y+16,'HID EVENTS '+q(hid.get('events'))+'  PRESS '+q(hid.get('raw_presses'))+'  RELEASE '+q(hid.get('raw_releases')),'base',rw)
        g.put(a,y+17,'HID BATCH '+q(hid.get('read_batches'))+'  DUP '+q(hid.get('suppressed_duplicates'))+'  ERR '+q(hid.get('errors')),'quiet',rw)
        g.put(a,y+18,hid_edge(hid)+'  UART GEN '+q(writer.get('generation')),'quiet',rw)
    if 17<=h<20:
        g.put(a,y+h-3,'HID  '+q(hid.get('events'))+' events   PRESS '+q(hid.get('raw_presses'))+'   RELEASE '+q(hid.get('raw_releases')),'base',rw)
        g.put(a,y+h-2,hid_edge(hid)+'  UART GEN '+q(writer.get('generation')),'quiet',rw)
    if h>=12:
        g.put(a,y+h-1,'TX '+q(writer.get('written_batches'))+'  PEND '+q(writer.get('pending_batches'))+'  DROP '+q(writer.get('dropped_batches'))+'  FAIL '+q(writer.get('failed_batches')),'quiet',rw)


def _voice(g,x,y,w,h,d,history):
    p=d.get('pipeline') or {}; cap=d.get('capture') or {}; t=p.get('times_ms') or {}; tasks=p.get('tasks') or {}
    a=x+1; rw=w-2
    outcome=nice(p.get('outcome'))
    pair= q(p.get('observed_pairs'))+'/'+q(p.get('expected_pairs'))
    g.marker(x,y,w,'VOICE',f'{outcome}  {pair}')
    group=max(1,rw//4)
    for i,(label,key,cl) in enumerate((('ASR','asr','asr'),('LLM','ttft','llm'),('TTS','ttfa','tts'),('PCM','host_play','pcm'))):
        gx=a+i*group
        g.put(gx,y+1,label+' '+q(t.get(key),' ms' if group>=12 else 'ms'),cl,group)
        if h>=17:
            v=t.get(key)
            g.bar(gx,y+2,group-2,v/2000 if finite(v) else None,cl)
    if h>=17:
        eventrow=y+4
        g.put(a,y+3,'−20s', 'quiet', rw)
        g.put(a+rw//2-3,y+3,'−10s', 'quiet', rw//2)
        g.put(a+rw-5,y+3,'NOW','quiet', 5)
    else:
        eventrow=y+2
    activity=p.get('activity') or {}
    # Fit the 40 authoritative 0.5-second bins. At narrow widths combine
    # adjacent bins by exact integer sum; never fabricate correlations.
    chartw=max(1,rw-12)
    bars=chartw
    for i,(key,label,cl) in enumerate(STAGES):
        v=activity.get(key);valid=isinstance(v,list) and len(v)==40 and all(finite(n) for n in v)
        if valid:
            counts=([sum(v[j*40//bars:(j+1)*40//bars]) for j in range(bars)] if bars<=40 else [v[j*40//bars] for j in range(bars)])
            chart=''.join('·' if n==0 else '░' if n==1 else '▒' if n<4 else '▓' if n<8 else '█' for n in counts)
            count=q(sum(v))
        else:
            chart='·'*bars;count=UNKNOWN
        g.put(a,eventrow+i,label,cl,5)
        for j,ch in enumerate(chart):
            g.put(a+5+j,eventrow+i,ch,cl if ch not in ('·','?') else 'rule' if ch=='·' else 'dim',1)
        g.put(a+rw-len(count),eventrow+i,count,'strong' if valid else 'dim',rw)
    metery=eventrow+5
    g.marker(x,metery,w,'AUDIO', 'dBFS')
    use=rw>=55 and h-(metery-y)>=6
    mw=min(25,rw//2) if use else max(4,rw-15)
    for i,(key,label,category) in enumerate((('rms','IN','audio'),('clean_rms','AEC','asr'),('ref_rms','REF','ref'))):
        v=db(cap.get(key));frac=(72+v)/72 if v is not None else None
        row=metery+1+i
        g.put(a,row,label,category,4)
        g.bar(a+4,row,mw,frac,category)
        g.put(a+5+mw,row, f'{v:6.1f}' if v is not None else '   —  ','strong' if v is not None else 'dim',7)
    if use:
        plotx=a+mw+15; plotw=x+w-1-plotx
        if plotw>=8:
            g.put(plotx,metery+1,'INPUT RMS     0 dBFS','quiet',plotw)
            ph=min(6,y+h-2-(metery+2))
            scope(g,plotx,metery+2,plotw,ph,history.samples if d else (),1,'audio')
            g.put(plotx,metery+2+ph,'−72 dBFS             NOW','quiet',plotw)
    if metery+4<y+h:
        g.put(a,metery+4,f'Last {q(p.get("gen_tok_s")," tok/s",1)}  TASK {q(tasks.get("active_tasks"))}   QUEUE {q(tasks.get("queued_chunks"))}','base',rw if not use else mw+12)
    if metery+5<y+h:
        g.put(a,metery+5,f'CAPTURE {q(cap.get("frames"))}  DROP {q(cap.get("drops"))}  BEAT {q(cap.get("heartbeat_s"),"s",1)}','quiet',rw if not use else mw+12)
    if y+h-3>=metery+6:
        extra=p.get('optional_ms') or {}
        g.put(a,metery+6,'TRACE DETAIL', 'heading',mw+12)
        g.put(a,metery+7,'Dispatch '+q(extra.get('dispatch'),' ms')+'   Token '+q(extra.get('token'),' ms'),'base',mw+12)
        g.put(a,metery+8,'Terminal '+q(extra.get('terminal'),' ms')+'   Valid '+q(extra.get('validation'),' ms'),'base',mw+12)
    # Provider report is the last completion, not a live inference speed.
    llm=p.get('llm') if isinstance(p.get('llm'),dict) else {}
    has_report=any(finite(llm.get(k)) for k in ('prompt_tokens','prompt_ms','prompt_tok_s','generated_tokens','decode_ms','decode_tok_s','load_ms','total_ms'))
    report=f'Last provider: prefill {q(llm.get("prompt_ms"),"ms",1)}  decode {q(llm.get("decode_ms"),"ms",1)}'
    full_report=has_report and y+h-1>=metery+12
    if full_report:
        left_width=mw+12 if use else rw
        g.put(a,metery+9,'Provider last completion','llm',left_width)
        g.put(a,metery+10,f'Prefill {q(llm.get("prompt_tokens"),"t")} {q(llm.get("prompt_ms"),"ms",1)} {q(llm.get("prompt_tok_s"),"t/s",1)}','llm',left_width)
        g.put(a,metery+11,f'Decode {q(llm.get("generated_tokens"),"t")} {q(llm.get("decode_ms"),"ms",1)} {q(llm.get("decode_tok_s"),"t/s",1)}','llm',left_width)
        g.put(a,metery+12,f'Load {q(llm.get("load_ms"),"ms",1)} Total {q(llm.get("total_ms"),"ms",1)}','llm',left_width)
    if y+h-1>=metery+6:
        if use and y+h-3>=metery+6:
            # Keep both optional timing rows. The audio plot occupies the
            # right side only. Show the provider summary only when fully visible.
            right_width=max(0,rw-mw-15)
            small=f'Last LLM {q(llm.get("prompt_ms"),"ms",1)} / {q(llm.get("decode_ms"),"ms",1)}'
            g.put(a+mw+15,y+h-1,small if has_report and len(small)<=right_width else 'PCM marker at host','llm' if has_report and len(small)<=right_width else 'quiet',right_width)
        elif not full_report:
            text=report if has_report and len(report)<=rw else 'Stage meters 0–2s   PCM marker at host' if h>=17 else 'PCM marker at host'
            g.put(a,y+h-1,text,'llm' if text==report else 'quiet',rw)



def _events(g,x,y,w,h,d,history,now):
    p=d.get('pipeline') or {}
    g.marker(x,y,w,'EVENTS',q(p.get('events_window'))+' in window')
    events=[]
    for item in p.get('tail') or ():
        if isinstance(item,(tuple,list)) and len(item)==2 and isinstance(item[0],str):
            ev,s=item
            events.append((s if finite(s) else None,nice(ev), 'strong' if safe(ev) in {'playback_finished','turn_complete'} else 'base'))
    for tick,msg in history.edges:
        events.append((max(0,now-tick),safe(msg),'warn' if 'lost' in msg or 'missing' in msg else 'quiet'))
    events.sort(key=lambda t:t[0] if finite(t[0]) else math.inf)
    for i,(s,ev,cl) in enumerate(events[:max(0,h-1-(1 if h>=5 else 0))],1):
        g.put(x+1,y+i,q(s,'s',1),'quiet',7)
        g.put(x+9,y+i,ev,cl,w-10)
    if not events: g.put(x+1,y+1,'No events received','dim',w-2)
    if h>=5:
        g.put(x+1,y+h-1,nice(p.get('edge'))+'  '+q(p.get('edge_age_s'),'s',1),'quiet',w-2)



def service_state(history,paused=False):
    sample=getattr(history,"service_log",None)
    if not isinstance(sample,dict):
        return "not installed",{}
    state=sample.get("state")
    age=time.time()-sample.get("observed_unix",0) if finite(sample.get("observed_unix")) else math.inf
    if not paused and age>8:
        return "stale",{}
    if state not in ("live","catching_up"):
        return nice(state),{}
    return "paused" if paused else nice(state),sample


def service_rows(sample,width,wrap=False):
    result=[]
    for row in sample.get("rows",[]):
        if not isinstance(row,dict):
            continue
        stamp=row.get("source_unix")
        source=finite(stamp)
        if not source: stamp=row.get("observed_unix")
        try:
            t=dt.datetime.fromtimestamp(stamp).strftime("%H:%M:%S") if finite(stamp) else "--:--:--"
        except (ValueError,OSError,OverflowError):
            t="--:--:--"
        sev=row.get("severity")
        tag={"INFO":"I","DEBUG":"D","WARNING":"W","ERROR":"E","CRITICAL":"C"}.get(sev,"?")
        style="alert" if sev in ("ERROR","CRITICAL") else "warn" if sev=="WARNING" else "base"
        prefix=(" " if source else "~")+t+" "+tag+" "
        # Already allowlisted projection; defensive strip controls in renderer.
        message=safe(row.get("message"))
        # safe() caps generic runtime values at 100; service rows are independently
        # bounded at 480 by the observer, retain all of that in the full log view.
        raw=row.get("message")
        if isinstance(raw,str):
            message=''.join(c for c in raw if c.isascii() and c.isprintable())[:480] or UNKNOWN
        space=max(1,width-len(prefix))
        chunks=(textwrap.wrap(message,width=space,break_long_words=True,break_on_hyphens=False) or ['']) if wrap else [message if len(message)<=space else message[:max(0,space-1)]+'…']
        for i,chunk in enumerate(chunks):
            result.append((prefix if i==0 else " "*len(prefix),chunk,style))
    return result


def _service(g,x,y,w,h,history,paused=False,scroll=0,wrap=False):
    state,sample=service_state(history,paused)
    extra=state.upper()
    g.marker(x,y,w,'SERVICE LOG',extra)
    a=x+1;rw=w-2
    if h<2:
        return
    if not sample:
        # File observation is independent of the HTTP feed. Never resurrect a
        # stale log or invent startup lines when the file is absent/untrusted.
        label={"not installed":"Installed AG only","unavailable":"Source unavailable","stale":"Source stale"}.get(state,"No service file")
        g.put(a,y+1,label,"warn" if state!="not installed" else "dim",rw)
        return
    filtered=q(sample.get("filtered"));skipped=q(sample.get("skipped_bytes"));rotation=q(sample.get("rotations"))
    if rw>=48:
        g.put(a,y+1,f"Filtered {filtered}   Gap {skipped} B   Rotations {rotation}   {len(sample.get('rows',[]))} retained   ~ observed time","quiet",rw)
    else:
        g.put(a,y+1,f"Filtered {filtered}  ~ seen","quiet",rw)
    lines=service_rows(sample,rw,wrap) if h>=3 else []
    if not lines and h>=3:
        g.put(a,y+2,"No allowlisted lines yet","dim",rw)
    visible=max(0,h-2)
    if not visible:
        return
    offset=min(max(0,scroll),max(0,len(lines)-visible))
    tail=lines[max(0,len(lines)-offset-visible):len(lines)-offset]
    for i,(prefix,word,style) in enumerate(tail):
        g.put(a,y+2+i,prefix,"quiet",rw)
        g.put(a+len(prefix),y+2+i,word,style,rw-len(prefix))


def log_detail(history,cols,rows,paused=False,scroll=0):
    width=max(16,cols-2);height=max(4,rows)-1
    g=Grid(width,height)
    g.put(0,0,"MISHKA   Service log","strong",width)
    if paused:g.put(max(0,width-6),0,"PAUSED","warn",6)
    _service(g,0,1,width,max(2,height-2),history,paused,scroll,True)
    g.put(0,height-1,"O Overview   J older   K newer   P pause   Q quit","quiet",width)
    return g.lines()


def overview(history,cols,rows,host,now,paused=False):
    width=max(16,cols-2); height=max(4,rows)-1
    g=Grid(width,height)
    live=history.last is not None and history.last_ok is not None and now-history.last_ok<=4
    stale=history.last is not None and not live
    d=history.current(now) if live else {}
    state='PAUSED' if paused else 'ONLINE' if live else 'STALE' if stale else 'OFFLINE'
    status='● '+('FEED ' if width>=64 and not paused else '')+state
    statusstyle='warn' if paused or stale else 'good' if live else 'alert'
    clock=dt.datetime.now().strftime('%H:%M:%S')
    g.put(0,0,'MISHKA  Engineering','strong',width)
    g.put(width-len(clock),0,clock,'quiet',len(clock))
    if width>=38:
        g.put(width-len(clock)-len(status)-3,0,status,statusstyle,len(status))
    else:
        g.put(0,1,status,statusstyle,width)
    if width>=38 and height>1:
        mode=nice(d.get('mode'))
        left=(nice(d.get('runtime'))+'    Boot '+nice(d.get('boot'))+'    '+mode if live else nice(history.error or 'No fresh feed'))
        fast=getattr(history,'fast_state',None)
        if live and d.get('hardwareAwaiting') is True:
            left='Await current hardware  '+left
        elif live and fast in ('realtime','slow fallback'):
            # Label the transport link, not an asserted hardware measurement.
            prefix='Realtime link ' if fast=='realtime' else 'Slow fallback '
            left=prefix+left
        # Generated status strings are ASCII/one-cell only; no terminal injection.
        if live and width>=64:
            badge=identity_badge(d)
            if len(left)+2+len(badge)<=width-18:left+='  '+badge
        g.put(0,1,left,'base' if live else 'warn',width-18)
        receipt_age=max(0.,now-history.last_ok) if history.last_ok is not None else None
        sample_age=history.source_age(now)
        def stamp(v):
            return q(v*1000,'ms') if finite(v) and v<1 else q(v,'s',1)
        # SRC = age of producer's snapshot, RX = local time since receipt.
        # Neither is device/acoustic latency; no age is invented across clocks.
        dual=f'SRC {stamp(sample_age)} RX {stamp(receipt_age)}'
        g.put(width-18,1,dual if len(dual)<=18 else f'SRC {q(sample_age,"s",1)} RX {q(receipt_age,"s",1)}','warn' if live and sample_age is None else 'quiet',18)
    if height>=21 and width>=64:
        # Main four quadrants across the full window. At the smallest normal
        # width each is still tall enough for all critical domains.
        split=max(1,int(width*.56)); right=split+2; rw=width-right
        roomy=width>=96 and height>=29
        log_h=max(5,min(9,height//5)) if roomy else 0
        remaining=height-3-log_h
        top=max(12,min(remaining-8,int(remaining*.58))) if roomy else max(12,min(height-11,int((height-4)*.60)))
        bottom_y=2+top; bottom_h=height-1-bottom_y-log_h
        log_y=bottom_y+bottom_h
        for yy in range(2,log_y): g.put(split+1,yy,'│','rule',1)
        _voice(g,0,2,split+1,top,d,history)
        _device(g,right,2,rw,top,d)
        _compact_host(g,0,bottom_y,split+1,bottom_h,history,host,now)
        if roomy:
            _events(g,right,bottom_y,rw,bottom_h,d,history,now)
            _service(g,0,log_y,width,log_h,history,paused)
        else:
            eh=3 if bottom_h>=9 else 2
            _events(g,right,bottom_y,rw,eh,d,history,now)
            _service(g,right,bottom_y+eh,rw,max(2,bottom_h-eh),history,paused)
    else:
        # Resizeable and honest in tiny shells, no hiding a disconnected status
        # and no overflowing horizontally. Details are always keyboard accessible.
        p=d.get('pipeline') or {}; c=d.get('capture') or {}
        g.marker(0,2,width,'VOICE')
        g.put(1,3,'ASR '+q((p.get('times_ms') or {}).get('asr'),'ms')+'  Last LLM '+q(p.get('gen_tok_s'),' tok/s',1),'base',width-2)
        g.put(1,4,'IN '+(f'{db(c.get("rms")):.1f} dBFS' if db(c.get('rms')) is not None else UNKNOWN),'base',width-2)
        g.marker(0,5,width,'DEVICE')
        cells=d.get('led'); cells=cells[:18] if isinstance(cells,list) else []
        known=sum(type(v) is int and v in (0,1) for v in cells)
        commands=f'{sum(type(v) is int and v==1 for v in cells)}/18' if known==18 else f'{known}/18 known'
        g.put(1,6,'HOOK '+safe(d.get('handset'))+'  LED '+commands,'base',width-2)
        _,hid_status,hid_style=hid_levels(d.get('hid') or {})
        g.put(1,7,hid_status+'  USB '+(str(sum((d.get('usb') or {}).get(k,{}).get('bound') is True and (d.get('usb') or {}).get(k,{}).get('fresh') is not False for k in ROLE_NAMES if k!='rfid'))+'/3 core' if live else UNKNOWN),hid_style,width-2)
        g.marker(0,8,width,'HOST')
        g.put(1,9,safe(host),'quiet',width-2)
        g.put(1,10,'EVENT '+nice(p.get('edge')),'quiet',width-2)
        if height>=14: _service(g,0,11,width,height-12,history,paused)
    if height>=2:
        g.put(0,height-1,' '*width,'base',width)
        footer='O Overview  V Voice  D Device  E Events  H Host  L Log   P pause   Q quit' if width>=78 else 'O Overview  V/D/E/H/L details  P pause  Q quit'
        g.put(0,height-1,footer,'quiet',width)
    return g.lines()
