"""본인의 당시 관측·도달 이력을 다시 감지해 짧은 탐색 목표 왕복을 재현한다."""
import json
import math
from pathlib import Path
import pytest
from test_frontier_completion_and_wall_retry import controller
from persona_evac.integration.station_connectors import compile_network
from persona_evac.integration.station_dynamics import visible_motion_target,append_motion_sample,pedestrian_geometry,update_stall_state
from persona_evac.integration.personal_space import OccludedSensor
from persona_evac.integration.fds_environment import FireField

CASES=json.loads(Path('tests/fixtures/recorded_observed_revisits.json').read_bytes())


def replay(case,seconds=60):
    config=json.loads(Path('configs/scenarios/gaehwasan.json').read_bytes());network=compile_network(config);fire=FireField(config)
    aid=case['agent_id'];area=case['area'];floor=case['floor'];start=case['time_s'];geometry=pedestrian_geometry(network['geometry'][area])
    ctl,sim,rt=controller(geometry,[{'id':aid,'position':case['position'],'speed':case['speed']}],target=case['position']);r=rt[aid]
    r.update(area=area,floor=floor,target=case['target'],stall_since=start,stall_origin=tuple(case['position']))
    mind=ctl.minds[aid];mind.profile=case['profile'];mind.selected={'priority':'explore','memory':[],'observations':[],'trait_refs':[],'movement':'continue'}
    ctl.areas={area:{'geometry':geometry,'sim':sim}};ctl.sensor=OccludedSensor(ctl.areas,network['nodes'],network['connectors'],fire,physical_config=config)
    for event in case['history']:
        if event['kind']=='local_hazard':
            r['pos']=tuple(event['position']);ctl.sensor.sense(mind.space,r,rt,event['time_s'])
        else:mind.space.mark_frontier_reached(area,event['position'],event['time_s'])
    mind.space.sensed_floor=floor
    initial=len(mind.space.map_for(area)['cells']);positions=[]
    for tick in range(round(seconds/.05)):
        now=start+tick*.05;r['pos']=tuple(sim.agent(r['jid']).position);ctl.tick(now)
        seen=visible_motion_target(sim,r,ctl.sensor,now)
        if tick%10==0:update_stall_state(r,now)
        k=fire.sample(floor,r['pos'],now)['extinction_per_m'];speed=case['speed']*max(.1,1-.057*k/.706)
        sim.agent(r['jid']).model.desired_speed=speed if seen and not r.get('navigation_blocked') else 0.
        before=r['pos'];sim.iterate();after=tuple(sim.agent(r['jid']).position);distance=math.dist(before,after)
        assert distance<=speed*.05+1e-6
        r['agent']['distance_walked_m']+=distance;append_motion_sample(r,now+.05,after)
        if tick%10==0:positions.append((now,after))
    times=[n['time_s'] for n in ctl.navigation_updates]
    returning_churn=[]
    for i in range(len(positions)-60):
        window=positions[i:i+61];t,p=window[0];end,q=window[-1]
        walked=sum(math.dist(a[1],b[1]) for a,b in zip(window,window[1:]))
        changes=sum(t<=u<=end for u in times)
        if walked>=12 and math.dist(p,q)<=2 and changes>=30:returning_churn.append(t)
    return {'walked_m':r['agent']['distance_walked_m'],'new_cells':len(mind.space.map_for(area)['cells'])-initial,
            'target_changes':len(times),'max_changes_in_30s':max((sum(t<=u<=t+30 for u in times) for t in times),default=0),
            'net_m':math.dist(case['position'],after),'navigation_blocked':r.get('navigation_blocked'),
            'returning_churn':returning_churn}


@pytest.mark.parametrize('case',CASES,ids=lambda c:f"{c['agent_id']}_{c['time_s']}")
def test_observed_frontier_replay_does_not_churn_submeter_targets(case,record_property):
    result=replay(case);record_property('replay',json.dumps(result))
    assert result['walked_m']>10 and not result['returning_churn'],result
