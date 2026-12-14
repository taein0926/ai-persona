"""폐쇄 뒤 화원 가장자리에서 후퇴가 끊기던 상황의 회귀 검사."""
import json
import math
from pathlib import Path
from types import SimpleNamespace

import jupedsim as jps
import pytest
from shapely.geometry import Point, box

from persona_evac.integration.fire_navigation import FireBarriers
from persona_evac.integration.fire_scenarios import build_fire_scenario
from persona_evac.integration.station_connectors import compile_network
from persona_evac.integration.station_dynamics import make_simulation, parameters, pedestrian_geometry
from persona_evac.integration.private_agents import PrivateController


def scenario():
    return build_fire_scenario(
        json.loads(Path('configs/scenarios/gaehwasan.json').read_text()),
        json.loads(Path('configs/scenarios/gaehwasan_stair_fire.json').read_text()))


def test_retreat_does_not_end_at_old_25cm_threshold():
    b=FireBarriers({'fire':{'rect':[5,1,2,6]}})
    sensor=SimpleNamespace(visible=lambda *args:True)
    r={'area':'A','floor':'B2','pos':(6,4)}
    assert b.escape_goal(sensor,r,50,box(0,0,12,8)) is not None
    r.update(pos=(7.251,4),fire_escape_goal=True)
    goal=b.escape_goal(sensor,r,51,box(0,0,12,8))
    assert goal is not None
    assert goal[0]>r['pos'][0]
    assert Point(goal).distance(box(5,1,7,7))>=1.05


def test_retreat_uses_visible_prefix_when_smoke_hides_far_endpoint():
    b=FireBarriers({'fire':{'rect':[5,1,2,6]}})
    sensor=SimpleNamespace(visible=lambda area,floor,p,q,t:math.dist(p,q)<=.13)
    r={'area':'A','floor':'B2','pos':(6,4)}
    goal=b.escape_goal(sensor,r,50,box(0,0,12,8))
    assert goal is not None and .05<math.dist(r['pos'],goal)<=.13


def test_retreat_finishes_after_clearance_and_does_not_start_for_distant_unseen_fire():
    b=FireBarriers({'fire':{'rect':[5,1,2,6]}})
    sensor=SimpleNamespace(visible=lambda *args:True)
    r={'area':'A','floor':'B2','pos':(3,4)}
    assert b.escape_goal(sensor,r,50,box(0,0,12,8)) is None
    r.update(pos=(6,4))
    goal=b.escape_goal(sensor,r,50,box(0,0,12,8))
    assert r.get('fire_retreat')
    r.update(pos=goal,fire_escape_goal=True)
    assert b.escape_goal(sensor,r,51,box(0,0,12,8)) is None
    assert 'fire_retreat' not in r


def test_observed_nearby_fire_prompts_retreat_when_normal_route_disappears_again():
    b=FireBarriers({'fire':{'rect':[5,1,2,6]}})
    sensor=SimpleNamespace(visible=lambda *args:True)
    r={'area':'A','floor':'B2','pos':(4.3,4)}
    geometry=box(0,0,12,8)
    assert b.escape_goal(sensor,r,60,geometry,route_unavailable=True) is None
    goal=b.escape_goal(sensor,r,60,geometry,observed=box(5,1,7,7),route_unavailable=True)
    assert goal is not None and goal[0]<r['pos'][0]


def test_missing_normal_route_continues_visible_retreat_beyond_first_clearance():
    b=FireBarriers({'fire':{'rect':[5,1,2,6]}})
    sensor=SimpleNamespace(visible=lambda *args:True)
    r={'area':'A','floor':'B2','pos':(6,4)};geometry=box(0,0,12,8)
    goal=b.escape_goal(sensor,r,60,geometry)
    r.update(pos=goal,fire_escape_goal=True)
    further=b.escape_goal(sensor,r,61,geometry,observed=box(5,1,7,7),route_unavailable=True)
    assert further is not None and Point(further).distance(box(5,1,7,7))>Point(goal).distance(box(5,1,7,7))+.5
    r.update(pos=further)
    assert b.escape_goal(sensor,r,62,geometry,route_unavailable=False) is None


def test_route_lost_after_resuming_can_search_away_from_own_previously_seen_fire():
    b=FireBarriers({'fire':{'rect':[8,1,2,6]}})
    sensor=SimpleNamespace(visible=lambda *args:True)
    r={'area':'A','floor':'B2','pos':(4,4),
       'fire_retreat_context':{'area':'A','floor':'B2','origin':(9,4),'direction':(-1,0)}}
    goal=b.escape_goal(sensor,r,70,box(0,0,14,8),observed=box(8,1,10,7),route_unavailable=True)
    assert goal is not None and goal[0]<3.5
    r.update(area='other',fire_retreat=None)
    assert b.escape_goal(sensor,r,70,box(0,0,14,8),observed=box(8,1,10,7),route_unavailable=True) is None


def test_existing_millimeter_wall_contact_allows_only_outward_retreat():
    geometry=box(0,0,10,8);start=(.216,4)
    assert FireBarriers._retreat_segment_clear(geometry,start,(.6,4),.22)
    assert not FireBarriers._retreat_segment_clear(geometry,start,(.1,4),.22)
    assert not FireBarriers._retreat_segment_clear(geometry,start,(.216,5),.22)


@pytest.mark.parametrize('pos',[(119.25599151606349,31.64124103500971),
                               (119.22062498733763,32.1291355031645)],ids=['leader_7','corner_56'])
def test_closed_stair_leader_resumes_retreat_even_without_observed_route(monkeypatch,pos):
    config=scenario();geometry=pedestrian_geometry(compile_network(config)['geometry']['A'])
    # 20261109T053707의 7번: 폐쇄 후 60~499초에 같은 위치에 정지했다.
    sim=make_simulation(geometry);stage=sim.add_waypoint_stage((119.32,pos[1]),.02)
    jid=sim.add_agent(parameters(pos,sim.add_journey(jps.JourneyDescription([stage])),stage,1.2))
    r={'agent':{'agent_id':7},'jid':jid,'area':'A','floor':'B2','pos':pos,'goal':(119.32,pos[1]),
       'target':'explore:none','phase':'walking','goal_is_portal':False,'fire_escape_goal':True,
       'navigation_blocked':'no_observed_reachable_frontier_or_portal','movement_block_reason':'route_unavailable'}
    controller=PrivateController.__new__(PrivateController)
    controller.fire=True;controller.areas={'A':{'geometry':geometry,'sim':sim}};controller.stairs={}
    controller.sensor=SimpleNamespace(fire_barriers=FireBarriers(config),visible=lambda *args:True)
    controller.minds={7:SimpleNamespace(pending=set(),space=SimpleNamespace(landmarks={}),selected=None)}
    # 관측한 일반 경로가 없는 상태에서도 화원으로부터의 국소 후퇴를 우선한다.
    controller.observation=lambda *args,**kwargs:{'options':[], 'memory':[], 'observations':[]}
    controller.set_target=lambda *args:None
    monkeypatch.setattr('persona_evac.integration.private_agents.resolve_private',lambda *args:('explore:none',None))
    for tick in range(120):
        r['pos']=tuple(sim.agent(jid).position)
        if tick%10==0:controller.update_navigation(r,60+tick*.05)
        if r.get('navigation_blocked'):break
        sim.agent(jid).model.desired_speed=controller.sensor.fire_barriers.limit_speed(r,60+tick*.05,.05,1.2)
        sim.iterate()
    assert math.dist(pos,sim.agent(jid).position)>.75
    assert Point(sim.agent(jid).position).distance(box(117,24,119,32))>1.
