import json
from pathlib import Path
from shapely.geometry import box
from persona_evac.integration.fire_connectivity_audit import FireConnectivityAudit
from persona_evac.integration.fire_scenarios import build_fire_scenario
from persona_evac.integration.station_connectors import compile_network
from persona_evac.integration.private_agents import PrivateController,PrivateMind


def test_recorded_pocket_is_really_isolated_after_fire_without_inventing_a_route():
    config=build_fire_scenario(json.loads(Path('configs/scenarios/gaehwasan.json').read_text()),
                              json.loads(Path('configs/scenarios/gaehwasan_stair_fire.json').read_text()))
    net=compile_network(config)
    audit=FireConnectivityAudit(config,{a:{'geometry':g} for a,g in net['geometry'].items()},net['connectors'],net['nodes'])
    p=(116.73565448539512,31.478281638836116)
    assert audit.classify('A','B2',p,49)['status']=='connected_to_open_portal'
    report=audit.classify('A','B2',p,60)
    assert report['status']=='isolated_by_active_fire'
    assert report['reachable_open_portals']==[] and 'A_W' in report['portals_without_fire_barriers']
    assert report['provided_to_person'] is False
    assert audit.classify('A','B2',(110.7782874984592,31.66940691541163),60)['status']=='isolated_by_active_fire'
    assert audit.classify('A','B2',(100,27),60)['status']=='connected_to_open_portal'


def test_partial_fire_with_body_width_bypass_is_connected():
    config={'fire':{'rect':[5,0,1,2]}}
    audit=FireConnectivityAudit(config,{'A':{'geometry':box(0,0,10,4)}},{'S':{'from_node':'n'}},
                                {'n':{'floor':'B2','area':'A','x':9,'y':2}})
    assert audit.classify('A','B2',(1,2),10)['status']=='connected_to_open_portal'


def test_final_report_distinguishes_physical_isolation_without_leaking_it_into_observations():
    config=build_fire_scenario(json.loads(Path('configs/scenarios/gaehwasan.json').read_text()),
                              json.loads(Path('configs/scenarios/gaehwasan_stair_fire.json').read_text()))
    net=compile_network(config);ctl=PrivateController.__new__(PrivateController)
    ctl.fire=True;ctl.physical_config=config;ctl.areas={a:{'geometry':g} for a,g in net['geometry'].items()}
    ctl.stairs=net['connectors'];ctl.nodes=net['nodes']
    a={'agent_id':174,'persona':{'uuid':'174'},'distance_walked_m':0.,'stair_wait_s':0.}
    mind=PrivateMind(a,{})
    ctl.minds={174:mind};pos=(116.73565448539512,31.478281638836116)
    ctl.runtime={174:{'agent':a,'phase':'walking','area':'A','floor':'B2','pos':pos,'goal':pos,
                      'target':'explore:none','navigation_blocked':'no_observed_reachable_frontier_or_portal'}}
    ctl.finalize(60)
    assert a['noncompletion_cause']=='physically_isolated_by_active_fire'
    assert a['physical_route_audit']['provided_to_person'] is False
    assert mind.space.observations==[]
    ctl.runtime[174]['incapacitated']=True
    ctl.finalize(60)
    assert a['noncompletion_cause']=='toxic_gas_exposure'
