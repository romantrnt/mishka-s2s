"""Isolated observer, no browser/stand access required."""
import http.client,json, time,threading, urllib.parse
from collections import deque
from types import SimpleNamespace as N
import pytest
from app.foundation.desk_routes import routes
from scripts.desk_web.broker import Desk
def test_grouping_is_source_trace_and_no_ids_or_content():
    rows=deque([{'timestamps_monotonic':{'vad_decision':4,'stt_result':5},'outcome':'completed','text':'PRIVATE','session_id':'PRIVATE'},dict(timestamps_monotonic={'llm_first_token':8,'tts_request':7,'first_audio_chunk':11,'playback_start':float('nan')},outcome='unexpected-private')])
    res=routes(rows,N(timestamps={'llm_request':0}),10)
    assert len(res)==3 and res[0]['points']==[6,5,None,None,None,None,None,None]
    assert res[1]['points']==[None,None,None,2,None,3,None,None] and res[1]['outcome'] is None
    assert res[2]['active'] and 'PRIVATE' not in json.dumps(res)
def test_trace_projection_bounded():
    assert len(routes([dict(timestamps_monotonic={'tts_request':1})]*100,None,2))==23
    assert not routes([dict(timestamps_monotonic={'tts_request':1})],None,99999)
def test_loopback_auth_one_time_no_cross_origin():
    with Desk(N(read=lambda:dict(seq=1)),0) as s:
        threading.Thread(target=s.serve_forever,daemon=True).start()
        host='127.0.0.1:'+str(s.server_port)
        def req(m,path,headers=None,body=None):
            h=http.client.HTTPConnection('127.0.0.1',s.server_port,timeout=2);h.request(m,path,body,headers or {});r=h.getresponse();data=r.read();ret=r.status,dict(r.getheaders()),data;h.close();return ret
        try:
            assert req('GET','/snapshot')[0]==401 and req('GET','/',{'Host':'not-local'})[0]==403
            tick=s.grant();body=urllib.parse.urlencode(dict(ticket=tick));hdr={'Content-Type':'application/x-www-form-urlencoded','Origin':'null'}
            assert req('POST','/unlock',{**hdr,'Origin':'https://example.test'},body)[0]==403
            status,headers,_=req('POST','/unlock',hdr,body);assert status==200 and 'HttpOnly' in headers['Set-Cookie']
            assert req('POST','/unlock',hdr,body)[0]==403
            auth={'Cookie':headers['Set-Cookie'].split(';')[0]}
            assert req('GET','/snapshot',auth)[2]==b'{"seq":1}'
            assert req('GET','/snapshot',{**auth,'Sec-Fetch-Site':'cross-site'})[0]==403
            assert req('GET','/',auth)[0]==200 and req('GET','/stand/health',auth)[0]==404
            assert req('GET','/topology.js',auth)[0]==200 and req('GET','/topology.js')[0]==401
        finally:s.shutdown()


def test_private_geometry_projection_fixed_paths_and_auth(tmp_path):
    from scripts.desk_web.geometry import load_geometry
    path='M0,0 L10,0 L10,10 Z'
    outline={'paths':{'housing':'NEVER-EXPOSE','bed':path,'receiver':path,**{f'key{i}':path for i in range(1,8)}},'private':'NEVER-EXPOSE'}
    art={'source_sha256':'NEVER-EXPOSE','keys':{str(i):{'bbox':[0,0,10,10],'color':'#ffffff','digit':path,'emblem':path if i>=6 else None,'cap':'NEVER-EXPOSE'} for i in range(1,8)}}
    (tmp_path/'cad-outline.json').write_text(json.dumps(outline));(tmp_path/'key-artwork.json').write_text(json.dumps(art))
    safe=load_geometry(tmp_path);assert len(safe['paths'])==9 and 'NEVER-EXPOSE' not in json.dumps(safe)
    outline['paths']['bed']='M0,0 <script>x</script>';(tmp_path/'cad-outline.json').write_text(json.dumps(outline));assert load_geometry(tmp_path) is None
    with Desk(N(read=lambda:dict(seq=1)),0) as s:
        s.geometry=safe;threading.Thread(target=s.serve_forever,daemon=True).start()
        def get(path,cookie=None):
            h=http.client.HTTPConnection('127.0.0.1',s.server_port,timeout=2);h.request('GET',path,headers={} if cookie is None else {'Cookie':cookie});r=h.getresponse();b=r.read();ret=r.status,b;h.close();return ret
        try:
            assert get('/device-geometry')[0]==401 and get('/device.js')[0]==401
            code,body=get('/device-geometry','desk_session='+s.key);assert code==200 and json.loads(body)==safe
            assert get('/device-geometry/../key-artwork.json','desk_session='+s.key)[0]==404
            assert get('/key-artwork.json','desk_session='+s.key)[0]==404
        finally:s.shutdown()
