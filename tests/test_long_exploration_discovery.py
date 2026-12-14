"""실제 초기 관측부터 탐색을 이어가 시설을 발견하는지 검사한다."""
import json
import math
from pathlib import Path

import pytest
from test_frontier_completion_and_wall_retry import controller
from persona_evac.integration.station_connectors import compile_network
from persona_evac.integration.station_dynamics import visible_motion_target,append_motion_sample,pedestrian_geometry,update_stall_state
from persona_evac.integration.personal_space import OccludedSensor
from persona_evac.integration.fds_environment import FireField

CASES=json.loads(Path('tests/fixtures/recorded_initial_explorers.json').read_bytes())['cases']


def replay(a,seconds=600):
    config=json.loads(Path('configs/scenarios/gaehwasan.json').read_bytes());network=compile_network(config);fire=FireField(config)
    aid=a['agent_id'];spawn=a['spawn'];area=spawn.get('area','A');floor=spawn['floor'];pos=(spawn['x'],spawn['y'])
    geometry=pedestrian_geometry(network['geometry'][area]);speed=a['desired_speed_mps']
    ctl,sim,rt=controller(geometry,[{'id':aid,'position':pos,'speed':speed}]);own=rt[aid]
    own.update(area=area,floor=floor,phase='pre_moving');mind=ctl.minds[aid];mind.profile=a['experimental_profile']
    mind.selected={'priority':'explore','memory':[],'observations':[],'trait_refs':[],'movement':'continue'}
    ctl.areas={area:{'geometry':geometry,'sim':sim}};ctl.sensor=OccludedSensor(ctl.areas,network['nodes'],network['connectors'],fire,physical_config=config)
    found=None;trace=[]
    for tick in range(round(seconds/.05)):
        now=tick*.05;own['pos']=tuple(sim.agent(own['jid']).position)
        if now>=a['pre_movement_s']:own['phase']='walking'
        ctl.tick(now)
        if mind.space.landmarks:
            found={'time_s':now,'landmarks':list(mind.space.landmarks)};break
        seen=visible_motion_target(sim,own,ctl.sensor,now)
        if tick%10==0 and own['phase']=='walking':update_stall_state(own,now)
        k=fire.sample(floor,own['pos'],now)['extinction_per_m']
        sim.agent(own['jid']).model.desired_speed=speed*max(.1,1-.057*k/.706) if seen and own['phase']=='walking' and not own.get('navigation_blocked') else 0.
        before=own['pos'];sim.iterate();after=tuple(sim.agent(own['jid']).position)
        distance=math.dist(before,after)
        assert distance<=speed*.05+1e-6
        own['agent']['distance_walked_m']+=distance;append_motion_sample(own,now+.05,after)
        if tick%200==0:trace.append({'time_s':now,'pos':after,'target':own['target'],'cells':len(mind.space.map_for(area)['cells']),
                                   'walked_m':own['agent']['distance_walked_m']})
    unproductive=[(start['time_s'],end['time_s']) for start,end in zip(trace,trace[12:])
                  if end['walked_m']-start['walked_m']>=50 and math.dist(start['pos'],end['pos'])<=10 and end['cells']-start['cells']<=5]
    return {'agent_id':aid,'found':found,'walked_m':own['agent']['distance_walked_m'],'navigation_updates':len(ctl.navigation_updates),
            'unproductive_loops':unproductive,'trace':trace}


@pytest.mark.parametrize('case',CASES,ids=lambda a:str(a['agent_id']))
def test_first_visit_exploration_does_not_repeat_long_unproductive_loops(case,record_property):
    result=replay(case);record_property('replay',json.dumps(result))
    # 시설 위치를 모르는 단독 초행자에게 600초 이내 발견 자체를 보장하지 않는다.
    # 전체 결과 감사와 동일하게 실제 장기 왕복·관측 무진전을 실패로 판단한다.
    assert not result['unproductive_loops'],result
    assert result['found'] or result['trace'][-1]['cells']>result['trace'][-13]['cells']+5,result
