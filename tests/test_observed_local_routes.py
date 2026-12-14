import json,math
from pathlib import Path
from types import SimpleNamespace

import jupedsim as jps
import pytest
from shapely.geometry import LineString,Point,Polygon,box
from shapely.affinity import translate
from shapely.ops import nearest_points

from persona_evac.integration.personal_space import PersonalSpace,OccludedSensor
from persona_evac.integration.observed_local_routes import ObservedLocalRoutes
from persona_evac.integration.station_connectors import compile_network
from persona_evac.integration.station_dynamics import make_simulation,parameters,pedestrian_geometry
from persona_evac.integration.private_agents import PrivateController,PrivateMind


def narrow():
    return Polygon([(0,0),(12,.48),(12,.94),(0,.46)])


def test_grid_misses_diagonal_body_width_passage_but_observed_polyline_connects_it():
    geometry=translate(narrow(),yoff=31.2);pos=(4,31.2+.16+.23)
    sensor=OccludedSensor({'A':{'geometry':geometry}}, {},{})
    r={'area':'A','floor':'B2','pos':pos,'phase':'walking','target':'explore:none'}
    old=PersonalSpace({'uuid':'old','province':'부산'})
    sensor.observe_local_passages=lambda *args,**kwargs:None
    sensor.sense(old,r,{1:r},0)
    assert not old.current_origin_links and not old.options('A',pos,1.,0)
    sensor=OccludedSensor({'A':{'geometry':geometry}}, {},{})
    space=PersonalSpace({'uuid':'new','province':'부산'});sensor.sense(space,r,{1:r},0)
    assert space.current_origin_links and space.options('A',pos,1.,0)
    observed=[o for o in space.observations if o['kind']=='local_passage_seen']
    assert observed
    for path in observed[0]['paths']:
        for a,b in zip(path,path[1:]):assert geometry.covers(LineString([a,b]).buffer(.22))


@pytest.mark.parametrize('pos',[(110.7782874984592,31.66940691541163),
                               (111.14850767433965,31.690031486966934)])
def test_recorded_corner_has_observed_return_route_and_physically_moves(pos):
    config=json.loads(Path('configs/scenarios/gaehwasan.json').read_text())
    geometry=pedestrian_geometry(compile_network(config)['geometry']['A'])
    if geometry.boundary.distance(Point(pos))<.22:
        # 진행 중 엔진에서 관측한 4mm 접촉은 신규 사람 추가 제약보다 작다.
        # 경로 생성은 원좌표에서 확인하고 물리 재시작만 1mm 여유 위치로 둔다.
        assert ObservedLocalRoutes(geometry).paths(pos,lambda q:True,lambda a,b:True)
        legal=tuple(nearest_points(geometry.buffer(-.221),Point(pos))[0].coords)[0]
        assert math.dist(legal,pos)<.01
        pos=legal
    sim=make_simulation(geometry);stage=sim.add_waypoint_stage(pos,.02)
    jid=sim.add_agent(parameters(pos,sim.add_journey(jps.JourneyDescription([stage])),stage,1.1))
    a={'agent_id':174,'desired_speed_mps':1.1,'distance_walked_m':0.,'stair_wait_s':0.,'decision_wait_s':0.,
       'persona':{'uuid':'174','province':'부산'}}
    profile={'traits':{k:{'level':'normal'} for k in ('crowd_avoidance','waiting_patience','risk_avoidance','exploration')}}
    ctl=PrivateController.__new__(PrivateController);ctl.areas={'A':{'geometry':geometry,'sim':sim}}
    ctl.sensor=OccludedSensor(ctl.areas,{},{});ctl.stairs={};ctl.minds={174:PrivateMind(a,profile)}
    ctl.navigation_updates=[];ctl.policy_versions={}
    r={'agent':a,'jid':jid,'pos':pos,'goal':pos,'area':'A','floor':'B2','phase':'walking','target':'explore:none',
       'goal_is_portal':False,'passing':False,'wait_streak':0,'stall_since':0}
    for tick in range(100):
        now=tick*.05;r['pos']=tuple(sim.agent(jid).position)
        if tick%10==0:
            ctl.sensor.sense(ctl.minds[174].space,r,{174:r},now);ctl.update_navigation(r,now)
        sim.agent(jid).model.desired_speed=1.1 if not r.get('navigation_blocked') else 0.
        before=sim.agent(jid).position;sim.iterate();a['distance_walked_m']+=math.dist(before,sim.agent(jid).position)
    assert math.dist(pos,sim.agent(jid).position)>1.,(r,ctl.minds[174].space.options('A',r['pos'],1.1,now,r['target']))


def test_hidden_corner_and_fire_blocked_edges_are_not_added_to_personal_map():
    geom=box(0,0,8,1).union(box(7,0,8,8))
    pos=(2,.5);builder=ObservedLocalRoutes(geom)
    def visible(q):return q[1]<1 and math.dist(pos,q)<=2.5
    paths=builder.paths(pos,visible,lambda a,b:LineString([a,b]).distance(Point(4,.5))>.5)
    assert paths
    assert all(visible(q) for p in paths for q in p)
    assert all(LineString([a,b]).distance(Point(4,.5))>.5 for p in paths for a,b in zip(p,p[1:]))
