import json
import math
from pathlib import Path

import jupedsim as jps
import pytest
from persona_evac.integration.station_connectors import compile_network, NativePassage
from persona_evac.integration.station_dynamics import make_simulation, parameters, portal_entry_clear,start_stair_entry_shadow


def setup_people(people,lane=5):
    net=compile_network(json.loads(Path('configs/scenarios/gaehwasan.json').read_text()))
    s=net['connectors']['A_W'];sim=make_simulation(net['geometry']['A'])
    goal=s['native_lane_specs'][lane]['entry'][:2]
    stage=sim.add_waypoint_stage(goal,.07);journey=sim.add_journey(jps.JourneyDescription([stage]))
    ids={p['agent_id']:sim.add_agent(parameters(p['position'],journey,stage,1.2)) for p in people}
    return s,sim,ids,NativePassage(s,make_simulation,parameters),net['geometry']['A']


def test_recorded_leader_enters_at_10s_without_waiting_for_people_behind_to_yield():
    case=json.loads(Path('tests/fixtures/recorded_aw_entry_10s.json').read_text())
    s,sim,ids,passage,geometry=setup_people(case['people'])
    origin=tuple(sim.agent(ids[52]).position)
    # 예전 고정 진입점 주위 52cm 검사는 실제 182번 때문에 실패했던 배치다.
    entry=s['native_lane_specs'][5]['entry'][:2]
    assert math.dist(entry,sim.agent(ids[182]).position)<.52
    assert portal_entry_clear(sim,ids[52],s,5,continuous=True)
    assert passage.enter(52,5,s['speed_mps'],origin)
    previous=passage.sample(52)[2]
    assert math.dist(previous,[*origin,0.])<1e-10
    for _ in range(160):
        passage.advance()
        _,_,xyz=passage.sample(52)
        assert math.dist(previous,xyz)<=s['speed_mps']*.05+1e-5
        for aid,jid in ids.items():
            if aid!=52:assert math.dist(xyz,[*sim.agent(jid).position,0.])>=.436
        previous=xyz
    assert passage.sample(52)[0]>.3
    assert 52 not in passage.entry_models


def test_followers_walk_into_the_space_opened_by_the_leader_without_yield():
    # 폭 중앙에서 실제 44cm 몸 간격으로 줄 선 세 명. 모든 이동은 보행 엔진이다.
    net=compile_network(json.loads(Path('configs/scenarios/gaehwasan.json').read_text()))
    x,y,_=net['connectors']['A_W']['native_lane_specs'][3]['entry']
    people=[{'agent_id':i+1,'position':(x-.07-i*.45,y)} for i in range(3)]
    s,sim,ids,passage,geometry=setup_people(people,3);entered={};guards=set()
    for tick in range(240):
        for aid in list(passage.occupants):
            progress,_,_=passage.sample(aid)
            if aid in guards and progress*passage.branches[0]['length']>=.85:
                sim.mark_agent_for_removal(ids[aid]);guards.remove(aid)
        for aid,jid in ids.items():
            if aid in entered:continue
            pos=tuple(sim.agent(jid).position)
            if math.dist(pos,(x,y))<.1 and portal_entry_clear(sim,jid,s,3,continuous=True) and passage.can_enter(3,pos):
                assert passage.enter(aid,3,s['speed_mps'],pos)
                assert math.dist(passage.sample(aid)[2],[*pos,0.])<1e-10
                start_stair_entry_shadow(sim,geometry,jid,s,3,s['speed_mps'])
                entered[aid]=tick*.05;guards.add(aid)
        passage.advance();sim.iterate()
        physical=[passage.sample(aid)[2] if aid in entered else [*sim.agent(jid).position,0.] for aid,jid in ids.items()]
        for i,a in enumerate(physical):
            for b in physical[i+1:]:assert math.dist(a,b)>=.436
    assert len(entered)==3,entered
    assert entered[1]==0 and max(entered.values())<8


def test_forward_person_still_blocks_entry_and_gates_keep_existing_clearance():
    people=[{'agent_id':1,'position':(85.57,29.4146666667)},
            {'agent_id':2,'position':(85.57+.44,29.4146666667)}]
    # 진행 방향 검사는 다른 엔진에 있는 사람도 몸을 관통해 통과시키지 않는다.
    from types import SimpleNamespace
    net=compile_network(json.loads(Path('configs/scenarios/gaehwasan.json').read_text()))
    s=net['connectors']['A_W']
    actors=[SimpleNamespace(id=p['agent_id'],position=p['position']) for p in people]
    sim=SimpleNamespace(agent=lambda aid:actors[aid-1],agents=lambda:actors)
    assert not portal_entry_clear(sim,1,s,3,continuous=True)


@pytest.mark.parametrize('speed',[.8,1.2,1.6])
def test_recorded_mouth_cluster_preserves_floor_stair_body_gaps_while_leader_moves(speed,record_property):
    case=json.loads(Path('tests/fixtures/recorded_aw_entry_10s.json').read_text())
    s,sim,ids,passage,geometry=setup_people(case['people']);entered={};guards=set();lanes={};origins={}
    for p in case['people']:
        aid=p['agent_id'];lane=min(range(6),key=lambda i:math.dist(p['position'],s['native_lane_specs'][i]['entry'][:2]))
        lanes[aid]=lane;goal=s['native_lane_specs'][lane]['entry'][:2]
        stage=sim.add_waypoint_stage(goal,.07)
        sim.switch_agent_journey(ids[aid],sim.add_journey(jps.JourneyDescription([stage])),stage)
        sim.agent(ids[aid]).model.desired_speed=speed
    minimum=math.inf
    for tick in range(400):
        for aid in list(passage.occupants):
            progress,_,_=passage.sample(aid)
            if aid in guards and progress*passage.branches[0]['length']>=.85:
                sim.mark_agent_for_removal(ids[aid]);guards.remove(aid)
        for aid,jid in ids.items():
            if aid in entered:continue
            pos=tuple(sim.agent(jid).position);lane=lanes[aid]
            if (math.dist(pos,s['native_lane_specs'][lane]['entry'][:2])<.1
                    and portal_entry_clear(sim,jid,s,lane,continuous=True) and passage.can_enter(lane,pos)):
                assert passage.enter(aid,lane,s['speed_mps'],pos)
                origins[aid]=pos
                assert math.dist(passage.sample(aid)[2],[*pos,0.])<1e-10
                start_stair_entry_shadow(sim,geometry,jid,s,lane,s['speed_mps'])
                entered[aid]=tick*.05;guards.add(aid)
        passage.advance();sim.iterate()
        physical=[(aid,passage.sample(aid)[2] if aid in entered else [*sim.agent(jid).position,0.]) for aid,jid in ids.items()]
        for i,(aid,a) in enumerate(physical):
            for bid,b in physical[i+1:]:
                minimum=min(minimum,math.dist(a,b))
                assert math.dist(a,b)>=.436,(aid,bid,tick,math.dist(a,b),origins,entered)
    assert 52 in entered and entered[52]==0
    assert len(entered)>=3,entered
    record_property('replay',json.dumps({'speed':speed,'entries':entered,'minimum_center_distance_m':minimum}))


def test_continuous_entry_keeps_headway_when_the_person_ahead_stops():
    s,sim,ids,p,geometry=setup_people([{'agent_id':1,'position':(85.55,29.4146666667)}],3)
    origin=tuple(sim.agent(ids[1]).position)
    assert p.enter(1,3,s['speed_mps'],origin)
    while p.sample(1)[0]*p.branches[0]['length']<1.45:p.advance()
    p.incapacitate(1)
    assert p.enter(2,3,s['speed_mps'],origin)
    for _ in range(200):
        p.advance()
        assert math.dist(p.sample(1)[2],p.sample(2)[2])>=.436


def test_real_station_simulation_uses_continuous_entry_without_model_calls(tmp_path,monkeypatch):
    from persona_evac.integration.station import StationRequest
    from persona_evac.integration.station_dynamics import simulate
    from persona_evac.llm.ollama import LocalOllama
    from station_fixtures import source
    def forbidden(*args,**kwargs):raise AssertionError('검증 중 모델 호출 금지')
    monkeypatch.setattr(LocalOllama,'generate',forbidden)
    monkeypatch.setenv('PERSONA_EVAC_OUTPUT',str(tmp_path))
    config=json.loads(Path('configs/scenarios/gaehwasan.json').read_text())
    case=json.loads(Path('tests/fixtures/recorded_aw_entry_10s.json').read_text())
    config['spawn_points']=[{'area':'A','floor':'B2','x':p['position'][0],'y':p['position'][1]} for p in case['people'][:10]]
    result=simulate(source(10),config,StationRequest(agent_count=10,duration_s=20,behavior_mode='off',profile_method='keyword_candidates'))
    assert result['movement_diagnostics']['overlap_pair_steps']==0
    passages=[p for p in result['passages'] if p['stair_id']=='A_W']
    assert len(passages)>=3
    for a in result['agents']:
        for left,right in zip(a['segments'],a['segments'][1:]):
            assert left['to']==right['from'],(a['agent_id'],left,right)
    # 원래 평지 진단에 빠졌던 서로 다른 엔진 사이의 실제 XYZ 몸 간격도 확인한다.
    from bisect import bisect_right
    heights={f['id']:f['elevation_m'] for f in result['scenario']['floors']}
    for tick in range(400):
        now=tick*.05;positions=[]
        for a in result['agents']:
            seg=next((s for s in a['segments'] if s['start']<=now<s['end']),None)
            if seg is None:continue
            if seg.get('native_motion'):
                motion=seg['native_motion'];i=max(0,bisect_right([v[0] for v in motion],now)-1)
                xyz=motion[i][1:4]
            else:
                f=(now-seg['start'])/(seg['end']-seg['start'])
                xyz=[seg['from'][k]+f*(seg['to'][k]-seg['from'][k]) for k in ('x','y')]+[heights[seg['from']['floor']]]
            positions.append((a['agent_id'],xyz))
        for i,(aid,a) in enumerate(positions):
            for bid,b in positions[i+1:]:assert math.dist(a,b)>=.43,(aid,bid,now,math.dist(a,b))


def test_continuous_bent_stair_entry_preserves_actual_xy_and_floor_height():
    net=compile_network(json.loads(Path('configs/scenarios/gaehwasan.json').read_text()))
    s=net['connectors']['H_E'];p=NativePassage(s,make_simulation,parameters)
    spec=s['native_lane_specs'][0];a,b=s['native_paths'][spec['branch']][:2]
    dx,dy=b[0]-a[0],b[1]-a[1];length=math.hypot(dx,dy)
    origin=(spec['entry'][0]-.05*dx/length-.02*dy/length,spec['entry'][1]-.05*dy/length+.02*dx/length)
    assert p.enter(1,0,s['speed_mps'],origin)
    assert math.dist(p.sample(1)[2],[*origin,spec['entry'][2]])<1e-9
    for _ in range(1600):
        progress,_,_=p.sample(1)
        if (1-progress)*p.branches[spec['branch']]['length']<=1.15:p.release_landing(1)
        p.advance()
        if p.ready(1):break
    assert p.ready(1)
    assert p.sample(1)[2][2]>7.9
