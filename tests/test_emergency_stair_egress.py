from copy import deepcopy
import json,math
from pathlib import Path

import jupedsim as jps
import pytest
from shapely.geometry import Point,box

from persona_evac.integration.fire_scenarios import build_fire_scenario,stair_fire_closure
from persona_evac.integration.fire_navigation import FireBarriers
from persona_evac.integration.fds_environment import geometry_hash
from persona_evac.integration.station_connectors import compile_network,NativePassage
from persona_evac.integration.station_dynamics import make_simulation,parameters,stair_mouth_lane,pedestrian_geometry
from persona_evac.integration.emergency_stair_egress import emergency_stair_route,eligible_fire_stair_waiters
from persona_evac.integration.private_agents import PrivateController,PrivateMind
from persona_evac.integration.personal_space import OccludedSensor
from persona_evac.integration.personal_space import PersonalSpace,SENSOR


@pytest.fixture
def setup():
    base=json.loads(Path('configs/scenarios/gaehwasan.json').read_text())
    definition=json.loads(Path('configs/scenarios/gaehwasan_stair_fire.json').read_text())
    c=build_fire_scenario(base,definition);return c,compile_network(c)


def test_retreat_policy_preserves_fds_input_hash(setup):
    c,_=setup;old=deepcopy(c);old.pop('navigation',None)
    assert geometry_hash(c)==geometry_hash(old)


def test_pocket_is_not_a_new_fire_retreat_destination_but_existing_person_can_return(setup):
    c,n=setup;b=FireBarriers(c)
    assert not b.flat_route_allowed('A','B2',(117.32,31.18),(115.9,31.7))
    assert b.flat_route_allowed('A','B2',(115.9,31.7),(116.6,31.8))
    assert not b.flat_route_allowed('A','B2',(115.9,31.7),(114.9,31.7))
    assert b.flat_route_allowed('A','B2',(117.32,31.18),(117.3312,30.899))


def test_recorded_174_before_spread_can_approach_upstairs_without_walking_deeper_into_fire(setup):
    c,n=setup;s=n['connectors']['A_E'];pos=(117.312872083078,31.1857634213939)
    route=emergency_stair_route(c,s,pos,50)
    assert stair_fire_closure(c,'A_E',50)
    assert route and route['lane']==0 and not route['at_entry']
    assert route['mouth'][1]<31.0
    assert emergency_stair_route(c,s,(119.5,30.8),50) is None
    assert emergency_stair_route(c,s,(118.9,30.8),50) is None


def test_recorded_174_chooses_stair_over_dead_end_and_enters_after_closure(setup):
    c,n=setup;s=n['connectors']['A_E'];geometry=pedestrian_geometry(n['geometry']['A'])
    sim=make_simulation(geometry);pos=(117.312872083078,31.1857634213939)
    stage=sim.add_waypoint_stage(pos,.02);jid=sim.add_agent(parameters(pos,sim.add_journey(jps.JourneyDescription([stage])),stage,1.1))
    agent={'agent_id':174,'persona':{'uuid':'174'},'desired_speed_mps':1.1,'distance_walked_m':0.,'stair_wait_s':0.}
    ctl=PrivateController.__new__(PrivateController);ctl.fire=True;ctl.physical_config=c
    ctl.areas={'A':{'geometry':geometry,'sim':sim}};ctl.stairs={'A_E':s};ctl.navigation_updates=[];ctl.policy_versions={}
    ctl.sensor=OccludedSensor(ctl.areas,n['nodes'],{'A_E':s},None,physical_config=c)
    ctl.sensor.fire_barriers=FireBarriers(c)
    ctl.minds={174:PrivateMind(agent,{})};ctl.minds[174].space.landmarks['A_E']={}
    ctl.observation=lambda *a,**k:{'options':[]}
    r={'agent':agent,'jid':jid,'pos':pos,'area':'A','floor':'B2','target':'explore:none','phase':'walking',
       'goal':pos,'goal_is_portal':False,'passing':False}
    passage=NativePassage(s,make_simulation,parameters);entered=None
    for tick in range(100):
        now=50+tick*.05;r['pos']=tuple(sim.agent(jid).position)
        if tick%2==0:ctl.update_navigation(r,now)
        lane=stair_mouth_lane(s,r['pos'])
        if lane is not None:
            r['entry_lane']=lane
            assert eligible_fire_stair_waiters(c,'A_E',s,[r],now)==[r]
            assert passage.enter(174,lane,s['speed_mps'],r['pos'])
            assert math.dist(passage.sample(174)[2],[*r['pos'],0.])<1e-9
            entered=now;break
        sim.agent(jid).model.desired_speed=ctl.sensor.fire_barriers.limit_speed(r,now,.05,1.1)
        sim.iterate()
        assert not box(110,31.1,116.9312,32.4).covers(Point(sim.agent(jid).position))
    assert entered is not None and entered<52
    for _ in range(200):passage.advance()
    assert passage.sample(174)[2][2]>1.


def test_visible_stair_width_is_recognized_even_when_center_and_lane_centers_are_hidden(setup):
    c,n=setup;s=n['connectors']['A_E'];g=pedestrian_geometry(n['geometry']['A'])
    class Smoke:
        def sample(self,*args):return {'extinction_per_m':SENSOR['smoke_contrast_budget']/.33,'temperature_c':20}
    sensor=OccludedSensor({'A':{'geometry':g}},n['nodes'],{'A_E':s},Smoke(),physical_config=c)
    p=(117.312872083078,31.1857634213939);node=n['nodes'][s['from_node']]
    assert not sensor.visible('A','B2',p,(node['x'],node['y']),49)
    assert not any(sensor.visible('A','B2',p,tuple(spec['entry'][:2]),49) for spec in s['native_lane_specs'])
    r={'area':'A','floor':'B2','pos':p,'phase':'walking'};space=PersonalSpace({'uuid':'174'})
    sensor.sense(space,r,{174:r},49)
    assert 'A_E' in space.landmarks and math.dist(p,space.landmarks['A_E']['position'])<.33


def test_new_fire_on_the_upward_flight_still_prevents_emergency_entry(setup):
    c,n=setup;c=deepcopy(c)
    c['fire']['stages'].append({'id':'blocked_flight','rect':[116.,28.,.5,3.],'start_s':0})
    assert emergency_stair_route(c,n['connectors']['A_E'],(117.312872083078,31.1857634213939),50) is None


def test_body_guard_prevents_new_entry_into_excluded_pocket_even_with_a_bad_goal(setup):
    c,n=setup;g=pedestrian_geometry(n['geometry']['A']);sim=make_simulation(g)
    stage=sim.add_waypoint_stage((116.1,31.6),.02)
    jid=sim.add_agent(parameters((117.3,31.6),sim.add_journey(jps.JourneyDescription([stage])),stage,1.1))
    barrier=FireBarriers(c);r={'area':'A','floor':'B2','pos':(117.3,31.6)}
    excluded=barrier.exclusions[0]['geometry']
    for tick in range(100):
        r['pos']=tuple(sim.agent(jid).position)
        sim.agent(jid).model.desired_speed=barrier.limit_speed(r,50+tick*.05,.05,1.1)
        sim.iterate()
        assert excluded.distance(Point(sim.agent(jid).position))>=.22-1e-9
