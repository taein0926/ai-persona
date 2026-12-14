import itertools
import json
import math
from pathlib import Path
from types import SimpleNamespace

import jupedsim as jps
import pytest
from persona_evac.integration.station_connectors import compile_network,NativePassage,ENTRY_TRANSITION_M
from persona_evac.integration.fire_scenarios import build_fire_scenario,stair_fire_closure
from persona_evac.integration.station_dynamics import (
    stair_mouth_lane,portal_entry_clear,start_stair_entry_shadow,make_simulation,parameters,
)

CASES=json.loads(Path('tests/fixtures/recorded_recurrent_stair_mouths.json').read_text())['cases']


@pytest.mark.parametrize('case',CASES,ids=['A_W_100s','A_E_40s'])
def test_recorded_free_mouth_was_rejected_by_the_old_small_waypoint_condition(case):
    config=json.loads(Path('configs/scenarios/gaehwasan.json').read_text())
    config=build_fire_scenario(config,json.loads(Path('configs/scenarios/gaehwasan_stair_fire.json').read_text()))
    net=compile_network(config);s=net['connectors'][case['stair']]
    people={p['agent_id']:SimpleNamespace(id=p['agent_id'],position=p['position']) for p in case['people']}
    sim=SimpleNamespace(agents=lambda:list(people.values()),agent=lambda aid:people[aid]);found=[]
    for aid,p in people.items():
        lane=stair_mouth_lane(s,p.position)
        if lane is None or not portal_entry_clear(sim,aid,s,lane,continuous=True):continue
        d=min(math.dist(p.position,row['entry'][:2]) for row in s['native_lane_specs'])
        if d>.1:found.append(aid)
    assert ({109,156,183} if case['stair']=='A_W' else {4,158})<=set(found)


@pytest.mark.parametrize('case',CASES,ids=['A_W_100s','A_E_40s'])
@pytest.mark.parametrize('speed',[.8,1.2,1.6])
def test_recurrent_cluster_enters_across_full_width_with_continuous_body_contacts(case,speed,record_property):
    config=json.loads(Path('configs/scenarios/gaehwasan.json').read_text())
    config=build_fire_scenario(config,json.loads(Path('configs/scenarios/gaehwasan_stair_fire.json').read_text()))
    net=compile_network(config);s=net['connectors'][case['stair']];geometry=net['geometry']['A']
    sim=make_simulation(geometry);p=NativePassage(s,make_simulation,parameters);ids={};lanes={};entered={};guards=set()
    for row in case['people']:
        aid=row['agent_id'];pos=row['position']
        lane=min(range(len(s['native_lane_specs'])),key=lambda i:math.dist(pos,s['native_lane_specs'][i]['entry'][:2]))
        goal=s['native_lane_specs'][lane]['entry'][:2];stage=sim.add_waypoint_stage(goal,.07)
        ids[aid]=sim.add_agent(parameters(pos,sim.add_journey(jps.JourneyDescription([stage])),stage,speed));lanes[aid]=lane
    minimum=math.inf;last_entry=-math.inf
    for tick in range(400):
        previous={aid:p.sample(aid)[2] for aid in entered}
        p.advance()
        for aid in list(guards):
            xyz=p.sample(aid)[2];sim.agent(ids[aid]).model.desired_speed=min(s['speed_mps'],math.dist(previous[aid][:2],xyz[:2])/.05)
            if p.sample(aid)[0]*p.branches[0]['length']>=ENTRY_TRANSITION_M:
                sim.mark_agent_for_removal(ids[aid]);guards.remove(aid)
        for aid,jid in ids.items():
            if aid in entered:continue
            if stair_fire_closure(config,case['stair'],case['time_s']+tick*.05):continue
            if tick*.05+1e-8<last_entry+1/s['entry_rate_per_s']:break
            pos=tuple(sim.agent(jid).position);lane=stair_mouth_lane(s,pos)
            if lane is not None and portal_entry_clear(sim,jid,s,lane,continuous=True) and p.can_enter(lane,pos):
                assert p.enter(aid,lane,s['speed_mps'],pos)
                assert math.dist(p.sample(aid)[2],[*pos,0.])<1e-10
                start_stair_entry_shadow(sim,geometry,jid,s,lane,s['speed_mps']);entered[aid]=tick*.05;guards.add(aid)
                last_entry=tick*.05
        sim.iterate()
        positions=[(aid,p.sample(aid)[2] if aid in entered else [*sim.agent(jid).position,0.]) for aid,jid in ids.items()]
        for (aid,a),(bid,b) in itertools.combinations(positions,2):
            proxy_gap=math.dist(sim.agent(ids[aid]).position,sim.agent(ids[bid]).position) if aid in guards and bid not in entered else None
            minimum=min(minimum,math.dist(a,b));assert math.dist(a,b)>=.436,(tick,aid,bid,math.dist(a,b),proxy_gap)
    assert ({109,156,183} if case['stair']=='A_W' else {4,158}) & set(entered)
    assert len(entered)>=5,entered
    if case['stair']=='A_E':assert all(case['time_s']+t<50 for t in entered.values())
    record_property('replay',json.dumps({'stair':case['stair'],'snapshot_s':case['time_s'],'speed':speed,'entries':entered,'minimum_center_distance_m':minimum}))


def test_center_of_stair_width_is_an_entry_even_between_fixed_lane_points():
    net=compile_network(json.loads(Path('configs/scenarios/gaehwasan.json').read_text()))
    s=net['connectors']['A_W'];a=s['native_paths'][0][0];position=tuple(a[:2])
    assert min(math.dist(position,p['entry'][:2]) for p in s['native_lane_specs'])>.3
    lane=stair_mouth_lane(s,position)
    assert lane in (2,3)
    passage=NativePassage(s,make_simulation,parameters)
    assert passage.enter(1,lane,s['speed_mps'],position)
    assert math.dist(passage.sample(1)[2],[*position,a[2]])<1e-10
    assert stair_mouth_lane(s,(position[0]-.3,position[1])) is None
    assert stair_mouth_lane(s,(position[0],position[1]+s['width_m'])) is None


@pytest.mark.parametrize('sid,aid',[('A_W',109),('A_E',4),('A_E',158)])
def test_person_actually_targeting_this_stair_can_enter_without_neighbors_yielding(sid,aid):
    # 실제 navigation_updates에서 이 시점의 해당 계단 선택을 별도 대조한 사람이다.
    case=next(c for c in CASES if c['stair']==sid)
    net=compile_network(json.loads(Path('configs/scenarios/gaehwasan.json').read_text()))
    s=net['connectors'][sid];rows={p['agent_id']:p['position'] for p in case['people']}
    actors={i:SimpleNamespace(id=i,position=xy) for i,xy in rows.items()}
    sim=SimpleNamespace(agents=lambda:list(actors.values()),agent=lambda i:actors[i])
    lane=stair_mouth_lane(s,rows[aid]);assert lane is not None
    assert portal_entry_clear(sim,aid,s,lane,continuous=True)
    passage=NativePassage(s,make_simulation,parameters)
    assert passage.enter(aid,lane,s['speed_mps'],rows[aid])
    for _ in range(50):
        passage.advance();xyz=passage.sample(aid)[2]
        for other,pos in rows.items():
            if other!=aid:assert math.dist(xyz,[*pos,0.])>=.436
    assert passage.sample(aid)[0]>.08
