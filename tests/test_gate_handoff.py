from types import SimpleNamespace

import jupedsim as jps
import pytest
from shapely.geometry import box

from persona_evac.integration.station_dynamics import make_simulation,parameters,visible_motion_target
from persona_evac.integration.private_agents import PrivateMind


@pytest.mark.parametrize('release',['timeout','absent','unseen','ahead'])
def test_yield_holds_for_visible_peer_and_releases_without_deadlock(release):
    sim=make_simulation(box(0,0,5,5));goal=(2.,2.);retreat=(1.,2.)
    stage=sim.add_waypoint_stage(goal,.07);back=sim.add_waypoint_stage(retreat,.07)
    jid=sim.add_agent(parameters(retreat,sim.add_journey(jps.JourneyDescription([back])),back,1.))
    peer_pos=(.5,2.) if release=='ahead' else (1.8,2.)
    peer=sim.add_agent(parameters(peer_pos,sim.add_journey(jps.JourneyDescription([stage])),stage,0.))
    r={'jid':jid,'area':'hall','floor':'B1','pos':retreat,'goal':goal,'goal_stage':stage,'passing':True,
       'manoeuvre_waypoints':{back:retreat},'portal_yield':{'priority_jps_id':peer,'goal':goal,'retreat':retreat}}
    sensor=SimpleNamespace(visible=lambda area,floor,p,q,t:True)
    if release!='ahead':
        assert visible_motion_target(sim,r,sensor,0)
        assert r['yield_holding'] and sim.agent(jid).stage_id==back
    if release=='absent':sim.mark_agent_for_removal(peer);sim.iterate()
    if release=='unseen':sensor.visible=lambda area,floor,p,q,t:tuple(q)!=peer_pos
    now=4. if release=='timeout' else 1.
    assert visible_motion_target(sim,r,sensor,now)
    assert not r['yield_holding'] and 'portal_yield' not in r
    assert sim.agent(jid).stage_id==stage


def test_backtracking_memory_is_blocked_but_floor_transfer_remains_success():
    mind=PrivateMind.__new__(PrivateMind);mind.history=[];mind.count=1
    mind.last={'time':0,'floor':'B1','target':'G','walked':0,'waited':0,'action':'navigate','position':(0.,0.)}
    r={'agent':{'distance_walked_m':7.,'stair_wait_s':0},'floor':'B1','phase':'walking','pos':(.1,0.),'stall_since':10}
    assert mind.outcome(r,10)['result']=='still_blocked'
    r['floor']='B0'
    assert mind.outcome(r,10)['result']=='reached_next_floor'


@pytest.mark.parametrize('phase',['on_stairs','waiting'])
def test_flat_position_is_not_a_progress_measure_during_transit_or_intentional_wait(phase):
    mind=PrivateMind.__new__(PrivateMind);mind.history=[];mind.count=1
    mind.last={'time':0,'floor':'B1','target':'G','walked':0,'waited':0,'action':'navigate','position':(0.,0.)}
    r={'agent':{'distance_walked_m':7.,'stair_wait_s':0},'floor':'B1','phase':phase,'pos':(.1,0.),'stall_since':10}
    assert mind.outcome(r,10)['result']=='advanced'
