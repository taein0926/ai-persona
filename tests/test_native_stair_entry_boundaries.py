"""실패 실행의 실측 좌표와 모든 계단 입구 경계에 대한 회귀 검사."""
import json
import math
from pathlib import Path
import runpy

import jupedsim as jps
import pytest
from shapely.geometry import Point

from persona_evac.integration.station_connectors import compile_network, NativePassage
from persona_evac.integration.station_dynamics import (
    make_simulation, parameters, stair_mouth_lane, refresh_stair_mouth_queue,
)

FAILED_POSITION = (136.5133724806977, 18.2922275597534)


@pytest.fixture(scope='module')
def network():
    return compile_network(json.loads(Path('configs/scenarios/gaehwasan.json').read_text(encoding='utf-8')))


def test_recorded_he_position_is_valid_on_floor_but_not_in_native_stair(network):
    stair=network['connectors']['H_E']
    passage=NativePassage(stair,make_simulation,parameters)
    floor=network['geometry'][network['nodes'][stair['from_node']]['area']]
    assert floor.boundary.distance(Point(FAILED_POSITION))>.52
    geometry=passage.branches[0]['bent_path'].geometry(stair['native_branch_width_m'])
    assert geometry.boundary.distance(Point(FAILED_POSITION))==pytest.approx(.21994488192869552)
    assert stair_mouth_lane(stair,FAILED_POSITION) is None
    assert not passage.can_enter(0,FAILED_POSITION)
    assert not passage.enter(1,0,stair['speed_mps'],FAILED_POSITION)
    assert not passage.occupants
    assert passage.branches[0]['sim'].agent_count()==0


def test_recorded_rejected_person_walks_into_stair_without_snapping_or_waiting_forever(network):
    stair=network['connectors']['H_E'];lane=0
    floor=network['geometry'][network['nodes'][stair['from_node']]['area']]
    sim=make_simulation(floor);passage=NativePassage(stair,make_simulation,parameters)
    stage=sim.add_waypoint_stage(stair['native_lane_specs'][lane]['entry'][:2],.07)
    jid=sim.add_agent(parameters(FAILED_POSITION,sim.add_journey(jps.JourneyDescription([stage])),stage,1.2))
    runtime={'phase':'queueing','pos':FAILED_POSITION,'entry_lane':lane,'arrived_at':0.,
             'agent':{'stair_wait_s':0.}}
    assert refresh_stair_mouth_queue(runtime,stair,2.) is None
    assert runtime['phase']=='walking' and runtime['agent']['stair_wait_s']==2.
    assert tuple(sim.agent(jid).position)==FAILED_POSITION
    previous=FAILED_POSITION
    for tick in range(100):
        sim.iterate();pos=tuple(sim.agent(jid).position);runtime['pos']=pos
        assert math.dist(previous,pos)<=1.2*.05+1e-6
        lane=refresh_stair_mouth_queue(runtime,stair,2.+(tick+1)*.05)
        if lane is not None:
            assert passage.enter(1,lane,stair['speed_mps'],pos)
            assert passage.sample(1)[2]==pytest.approx([*pos,4.])
            break
        previous=pos
    else:pytest.fail('유효하지 않은 진입 좌표에서 다시 걸어 들어오지 못했습니다.')
    assert tick<20
    assert runtime['agent']['stair_wait_s']==2.  # 재보행 중 대기 시간을 중복 집계하지 않는다.
    for _ in range(2000):
        progress,_,_=passage.sample(1)
        if (1-progress)*passage.branches[0]['length']<=1.15:passage.release_landing(1)
        passage.advance()
        if passage.ready(1):break
    assert passage.ready(1),(passage.sample(1),passage.engine_position(1))
    assert passage.sample(1)[2][2]>7.9


def test_queue_keeps_wait_priority_and_updates_lane_only_inside_safe_mouth(network):
    stair=network['connectors']['A_W'];pos=tuple(stair['native_lane_specs'][4]['entry'][:2])
    runtime={'phase':'queueing','pos':pos,'entry_lane':0,'arrived_at':3.,'agent':{'stair_wait_s':1.}}
    assert refresh_stair_mouth_queue(runtime,stair,8.)==4
    assert runtime['phase']=='queueing' and runtime['arrived_at']==3.
    assert runtime['entry_lane']==4 and runtime['agent']['stair_wait_s']==1.
    # 대기 중 입구를 벗어나면 이전 대기를 한 번만 정산하고 다시 걷는다.
    runtime['pos']=(pos[0]-.3,pos[1])
    assert refresh_stair_mouth_queue(runtime,stair,9.) is None
    assert runtime['phase']=='walking' and runtime['agent']['stair_wait_s']==7.
    assert refresh_stair_mouth_queue(runtime,stair,10.) is None
    assert runtime['agent']['stair_wait_s']==7.


@pytest.mark.parametrize('sid',['A_W','A_E','B_W','B_E','H_E'])
def test_exact_wall_radius_is_rejected_before_native_insertion(network,sid):
    stair=network['connectors'][sid]
    passage=NativePassage(stair,make_simulation,parameters)
    for branch,path in enumerate(stair['native_paths']):
        lane=next(i for i,spec in enumerate(stair['native_lane_specs']) if spec['branch']==branch)
        a,b=path[:2];dx,dy=b[0]-a[0],b[1]-a[1];length=math.hypot(dx,dy)
        for sign in (-1,1):
            lateral=sign*(stair['native_branch_width_m']/2-.22)
            pos=(a[0]-lateral*dy/length,a[1]+lateral*dx/length)
            assert not passage.can_enter(lane,pos)
            assert not passage.enter(1,lane,stair['speed_mps'],pos)
            assert stair_mouth_lane(stair,pos) is None


@pytest.mark.parametrize('sid,branch',[('A_W',0),('A_E',0),('B_W',0),('B_E',0),('H_E',0),('H_E',1)])
@pytest.mark.parametrize('side',[-1,1])
def test_every_branch_walks_from_both_safe_edges_to_upper_landing(network,sid,branch,side):
    stair=network['connectors'][sid]
    lane=min((i for i,spec in enumerate(stair['native_lane_specs']) if spec['branch']==branch),
             key=lambda i:side*-stair['native_lane_specs'][i]['offset'])
    a,b=stair['native_paths'][branch][:2];dx,dy=b[0]-a[0],b[1]-a[1];length=math.hypot(dx,dy)
    lateral=side*(stair['native_branch_width_m']/2-.22-.001)
    pos=(a[0]-.14*dx/length-lateral*dy/length,a[1]-.14*dy/length+lateral*dx/length)
    passage=NativePassage(stair,make_simulation,parameters)
    assert stair_mouth_lane(stair,pos)==lane
    assert passage.enter(1,lane,stair['speed_mps'],pos)
    assert passage.sample(1)[2]==pytest.approx([*pos,a[2]])
    for tick in range(2200):
        progress,_,_=passage.sample(1)
        if (1-progress)*passage.branches[branch]['length']<=1.15:passage.release_landing(1)
        passage.advance()
        if passage.ready(1):break
    assert passage.ready(1),(sid,branch,side,passage.sample(1))
    assert passage.sample(1)[2][2]==pytest.approx(stair['native_paths'][branch][-1][2],abs=.05)


def test_all_actual_stair_branches_full_width_and_both_mouth_ends(record_property):
    report=runpy.run_path('scripts/audit_native_stair_entries.py')['audit']()
    assert {row['id'] for row in report['stairs']}=={'A_W','A_E','B_W','B_E','H_E'}
    assert sum(row['branches'] for row in report['stairs'])==6
    assert report['totals']['points']==829
    assert report['totals']['source_floor_valid']==829
    assert report['totals']['admitted']>500
    assert report['totals']['admitted']+report['totals']['rejected']==829
    for key in ('unsafe_claims','engine_errors','mouth_mismatches'):
        assert report['totals'][key]==0,report
    assert report['totals']['fixed_errors']==0
    assert {'E_1','E_2'}<={row['id'] for row in report['fixed_entries']}
    assert any(row['kind']=='fare_gate' for row in report['fixed_entries'])
    record_property('actual_native_entry_sweep',json.dumps(report['totals']))
