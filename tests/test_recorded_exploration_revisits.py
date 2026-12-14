"""당시까지 관측한 지도·도달 기록을 복원해 개인 탐색 제어기를 재현한다."""
import json
import math
from pathlib import Path

import pytest
from shapely.geometry import Point

from persona_evac.integration.fds_environment import FireField
from persona_evac.integration.personal_space import OccludedSensor
from persona_evac.integration.station_connectors import compile_network
from persona_evac.integration.station_dynamics import visible_motion_target,append_motion_sample,update_stall_state
from test_frontier_completion_and_wall_retry import controller

CASES=json.loads(Path('tests/fixtures/recorded_exploration_loops.json').read_bytes())


def replay(case,seconds=60):
    config=json.loads(Path('configs/scenarios/gaehwasan.json').read_bytes());network=compile_network(config)
    area=case['area'];geometry=network['geometry'][area];aid=case['agent_id'];start=case['time_s']
    ctl,sim,rt=controller(geometry,[{'id':aid,'position':case['position'],'speed':case['speed_mps']}])
    r=rt[aid];r.update(area=area,floor=case['floor'],target=case['target'],stall_since=start);mind=ctl.minds[aid]
    mind.profile=case['profile'];mind.selected={'priority':'explore','memory':[],'observations':[],'trait_refs':[],'movement':'continue'}
    ctl.areas={area:{'geometry':geometry,'sim':sim}};fire=FireField(config)
    ctl.sensor=OccludedSensor(ctl.areas,{}, {},fire,physical_config=config)
    space=mind.space;m=space.map_for(area);m['adaptive']=True
    for x,y,t in case['cells']:
        m['cells'].add((x,y));m['cell_first_seen'][x,y]=t
    for x,y,u,v,t in case['edges']:
        a=(x,y);b=(u,v)
        if a in m['cells'] and b in m['cells']:
            m['edges'].setdefault(a,{})[b]=math.dist((2*x,2*y),(2*u,2*v));m['edge_first_seen'][a,b]=t
            if math.dist(a,b)<1:m.setdefault('fine_cells',set()).update((a,b))
    for event in case['reached']:
        space.mark_frontier_reached(event['area'],event['position'],event['time_s'])
    positions=[];walked=0.;initial=len(m['cells'])
    for tick in range(round(seconds/.05)):
        now=start+tick*.05;r['pos']=tuple(sim.agent(r['jid']).position)
        ctl.tick(now)
        seen=visible_motion_target(sim,r,ctl.sensor,now)
        if tick%10==0:update_stall_state(r,now)
        k=fire.sample(r['floor'],r['pos'],now)['extinction_per_m']
        speed=case['speed_mps']*max(.1,1-.057*k/.706)
        sim.agent(r['jid']).model.desired_speed=speed if seen and not r.get('navigation_blocked') else 0.
        old=r['pos'];sim.iterate();pos=tuple(sim.agent(r['jid']).position)
        distance=math.dist(old,pos);walked+=distance;r['agent']['distance_walked_m']+=distance
        append_motion_sample(r,now+.05,pos)
        assert distance<=speed*.05+1e-6 and geometry.covers(Point(pos))
        if tick%10==0:positions.append(pos)
    changes=[n['time_s'] for n in ctl.navigation_updates]
    loops=sum(sum(math.dist(a,b) for a,b in zip(positions[i:i+60],positions[i+1:i+61]))>=12
              and math.dist(positions[i],positions[i+60])<=2 for i in range(len(positions)-60))
    returning_churn=[start+i*.5 for i in range(len(positions)-60)
        if sum(math.dist(a,b) for a,b in zip(positions[i:i+60],positions[i+1:i+61]))>=12
        and math.dist(positions[i],positions[i+60])<=2
        and sum(start+i*.5<=t<=start+i*.5+30 for t in changes)>=30]
    return {'walked_m':walked,'net_m':math.dist(case['position'],pos),'new_cells':len(m['cells'])-initial,
            'target_changes':len(changes),'max_changes_in_30s':max((sum(t<=u<=t+30 for u in changes) for t in changes),default=0),
            'returning_windows':loops,'returning_churn':returning_churn,'navigation_blocked':r.get('navigation_blocked')}


@pytest.mark.parametrize('case',CASES,ids=lambda c:f"{c['agent_id']}_{c['time_s']}")
def test_recorded_exploration_does_not_churn_nearby_goals(case,record_property):
    result=replay(case);record_property('replay',json.dumps(result))
    assert result['walked_m']>10 and not result['returning_churn'],result
    assert result['new_cells']>0 and not result['navigation_blocked'],result
