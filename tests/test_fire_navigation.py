from types import SimpleNamespace
import math

import jupedsim as jps
from shapely.geometry import Point,LineString,box
from persona_evac.integration.fire_navigation import FireBarriers
from persona_evac.integration.personal_space import PersonalSpace,OccludedSensor
from persona_evac.integration.station_dynamics import make_simulation,parameters


def config():
    return {'fire':{'floor':'B2','stages':[
        {'id':'initial','rect':[25,1,1,1],'start_s':0},
        {'id':'spread','rect':[5,1,2,6],'start_s':50}]}}


def test_staged_guard_respects_activation_floor_offset_and_fire_off():
    b=FireBarriers(config());r={'floor':'B2','pos':(4.7,4)}
    assert b.limit_speed(r,49.95,.05,2)==2
    assert 0<b.limit_speed(r,50,.05,2)<2
    r['pos']=(4.778,4)
    assert b.limit_speed(r,50.05,.05,2)<.04
    assert b.active('B1',60)==[] and FireBarriers().active('B2',60)==[]
    c=config();c['fire']['evacuation_start_s']=20
    assert len(FireBarriers(c).active('B2',30))==2


def test_real_engine_never_walks_into_an_active_fire_after_time_boundary():
    sim=make_simulation(box(0,0,12,8));stage=sim.add_waypoint_stage((10,4),.01)
    jid=sim.add_agent(parameters((4,4),sim.add_journey(jps.JourneyDescription([stage])),stage,2))
    b=FireBarriers(config());r={'floor':'B2','pos':(4,4)}
    for tick in range(100):
        r['pos']=tuple(sim.agent(jid).position)
        sim.agent(jid).model.desired_speed=b.limit_speed(r,50+tick*.05,.05,2)
        sim.iterate()
        assert Point(sim.agent(jid).position).distance(box(5,1,7,7))>=.22


def test_fire_starting_under_a_person_allows_escape_then_blocks_reentry():
    b=FireBarriers(config());r={'floor':'B2','area':'A','pos':(6,4)}
    assert b.limit_speed(r,50,.05,1)==1
    sensor=SimpleNamespace(visible=lambda *args:True)
    goal=b.escape_goal(sensor,r,50,box(0,0,12,8))
    assert goal and Point(goal).distance(box(5,1,7,7))>.24
    r['pos']=goal
    b.limit_speed(r,51,.05,1)
    assert ('B2','spread') not in r['fire_escape_zones']
    r['pos']=(4.78,4)
    assert b.limit_speed(r,52,.05,1)<1e-10


def test_private_paths_avoid_only_observed_fire_and_can_route_around_it():
    geometry=box(0,0,30,8)
    areas={'A':{'geometry':geometry}}
    class Fire:
        def sample(self,*args):return {'extinction_per_m':0,'temperature_c':20}
    sensor=OccludedSensor(areas,{}, {},Fire(),physical_config=config())
    space=PersonalSpace({'uuid':'fire-observation','province':'부산'})
    from persona_evac.integration.personal_space import station_route_memories,cell_key
    space.prior_maps=station_route_memories(areas,[])
    r={'floor':'B2','area':'A','pos':(3,4),'phase':'walking'}
    sensor.sense(space,r,{1:r},49)
    assert 'A' not in space.observed_fire
    sensor.sense(space,r,{1:r},50)
    observed=space.observed_fire['A']
    assert observed.intersects(box(5,1,7,7))
    assert not observed.intersects(box(25,1,26,2))
    assert not space.fire_clear('A',(3,4),(9,4))
    assert space.fire_clear('A',(3,.5),(9,.5))
    distances,previous=space.shortest('A',r['pos'])
    assert distances[cell_key((9,4))]>6
    for end,start in previous.items():
        from persona_evac.integration.personal_space import cell_pos
        assert space.fire_clear('A',cell_pos(start),cell_pos(end))


def test_real_engine_walks_out_of_new_fire_and_retains_mobility_at_boundary():
    sim=make_simulation(box(0,0,12,8));b=FireBarriers(config())
    r={'floor':'B2','area':'A','pos':(6,4)}
    b.limit_speed(r,50,.05,1)
    goal=b.escape_goal(SimpleNamespace(visible=lambda *args:True),r,50,box(0,0,12,8))
    stage=sim.add_waypoint_stage(goal,.01)
    jid=sim.add_agent(parameters(r['pos'],sim.add_journey(jps.JourneyDescription([stage])),stage,1))
    for tick in range(120):
        r['pos']=tuple(sim.agent(jid).position)
        sim.agent(jid).model.desired_speed=b.limit_speed(r,50+tick*.05,.05,1)
        sim.iterate()
    assert Point(sim.agent(jid).position).distance(box(5,1,7,7))>.25
    assert not r['fire_escape_zones']
