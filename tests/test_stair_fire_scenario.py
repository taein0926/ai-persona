from copy import deepcopy
import json
from pathlib import Path

import pytest
from shapely.geometry import LineString, box

from persona_evac.integration.fire_scenarios import build_fire_scenario,stair_fire_closure
from persona_evac.integration.fds_station_geometry import write_station_fds
from persona_evac.integration.personal_space import OccludedSensor,PersonalSpace


def scenario():
    base=json.loads(Path('configs/scenarios/gaehwasan.json').read_text(encoding='utf8'))
    definition=json.loads(Path('configs/scenarios/gaehwasan_stair_fire.json').read_text(encoding='utf8'))
    return base,definition,build_fire_scenario(base,definition)


def test_variant_preserves_base_and_has_immediate_peak_and_50_second_spread(tmp_path):
    base,definition,c=scenario()
    assert c['fire']['stages'][0]['full_s']==0
    assert all(s['start_s']==50 for s in c['fire']['stages'][1:])
    assert base['fire']['stages'][0]['car_id']==4
    assert 'stair_closures' not in base['fire']
    c['floors'][0]['id']='CHANGED'
    assert base['floors'][0]['id']!='CHANGED'
    _,_,c=scenario()
    deck=tmp_path/'gaehwasan.fds';write_station_fds(c,deck)
    text=deck.read_text(encoding='utf8')
    assert '&TIME T_END=500.0 /' in text
    assert "&RAMP ID='GROWTH_0', T=0.0, F=1.0 /" in text
    assert "&RAMP ID='GROWTH_0', T=0.0, F=0.0 /" not in text
    for i in (1,2):
        assert f"&RAMP ID='GROWTH_{i}', T=50.0, F=0.0 /" in text
        assert f"&RAMP ID='GROWTH_{i}', T=80.0, F=1.0 /" in text
    assert "&SURF ID='CAR_2', HRRPUA=200.0," in text
    # 입력 면적을 달리해도 각 화원의 총 지정 발열률은 2MW이다.
    assert sum(s['peak_hrr_kw'] for s in c['fire']['stages'])==c['fire']['peak_hrr_kw']


def test_entrance_fire_spans_stair_width_and_is_adjacent_to_car_six():
    _,_,c=scenario();stair=next(s for s in c['stairs'] if s['id']=='A_E')
    x,y,w,h=c['fire']['stages'][-1]['rect'];front=box(x,y,x+w,y+h)
    px,py,_=stair['path_xyz'][0]
    assert front.covers(LineString([(x+.1,py-stair['width_m']/2),(x+.1,py+stair['width_m']/2)]))
    assert abs(x-px)<.1
    car=next(car for car in c['train']['cars'] if car['id']==6)
    x,y,w,h=c['fire']['stages'][0]['rect']
    assert LineString([car['a'],car['b']]).buffer(car['width_m']/2,cap_style=2).covers(box(x,y,x+w,y+h))


def test_closure_boundary_offset_and_unaffected_stairs():
    base,_,c=scenario()
    assert stair_fire_closure(c,'A_E',49.999) is None
    assert stair_fire_closure(c,'A_E',50)['scope']=='new_entries'
    assert stair_fire_closure(c,'A_E',600)
    assert stair_fire_closure(c,'A_W',100) is None
    assert stair_fire_closure(base,'A_E',100) is None
    c['fire']['evacuation_start_s']=20
    assert stair_fire_closure(c,'A_E',29.999) is None
    assert stair_fire_closure(c,'A_E',30)


def test_mismatched_fire_and_closure_time_is_rejected():
    base,definition,_=scenario();definition=deepcopy(definition)
    definition['fire_overrides']['stair_closures'][0]['start_s']=49
    with pytest.raises(ValueError,match='시각'):build_fire_scenario(base,definition)


def test_observed_closure_removes_option_but_hidden_closure_is_not_leaked():
    areas={'test':{'geometry':box(0,0,30,8)}}
    nodes={'near':{'area':'test','floor':'B2','x':4,'y':2},
           'far':{'area':'test','floor':'B2','x':26,'y':2}}
    stairs={'A_E':{'from_node':'near'},'HIDDEN':{'from_node':'far'}}
    class Fire:
        def sample(self,*args):return {'extinction_per_m':0,'temperature_c':20}
    c={'fire':{'stair_closures':[{'stair_id':sid,'start_s':50} for sid in stairs]}}
    sensor=OccludedSensor(areas,nodes,stairs,Fire(),physical_config=c)
    space=PersonalSpace({'uuid':'stair-fire-test','province':'부산'})
    r={'area':'test','floor':'B2','pos':(2,2),'phase':'walking'}
    sensor.sense(space,r,{1:r},49)
    assert 'A_E' in {p['id'] for p in space.options('test',r['pos'],1,49)}
    changed=sensor.sense(space,r,{1:r},50)
    assert changed['critical']
    assert space.landmarks['A_E']['current_state']['entry_blocked']
    assert 'A_E' not in {p['id'] for p in space.options('test',r['pos'],1,50)}
    assert 'HIDDEN' not in space.landmarks
    # 꺼진 화재는 동일한 시나리오 설정에도 계단 차단 관측을 만들지 않는다.
    space=PersonalSpace({'uuid':'stair-fire-off','province':'부산'})
    sensor=OccludedSensor(areas,nodes,stairs,None,physical_config=c)
    sensor.sense(space,r,{1:r},50)
    assert not space.landmarks['A_E']['current_state'].get('entry_blocked')


def test_legacy_deck_is_unchanged(tmp_path):
    base,_,_=scenario();deck=tmp_path/'gaehwasan.fds'
    write_station_fds(base,deck)
    assert deck.read_bytes()==Path('configs/fds/gaehwasan.fds').read_bytes()
