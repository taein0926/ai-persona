import importlib.util
import math
from pathlib import Path

spec=importlib.util.spec_from_file_location('recurrence',Path('scripts/audit_movement_recurrence.py'))
module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)


def result(points,status='walking'):
    segments=[{'start':float(i),'end':float(i+1),'status':status,
               'from':{'floor':'B1','x':p[0],'y':p[1]},'to':{'floor':'B1','x':q[0],'y':q[1]}}
              for i,(p,q) in enumerate(zip(points,points[1:]))]
    return {'summary':{'total_time_s':len(points)-1},'agents':[{'agent_id':1,'segments':segments,
            'evacuation_time_s':None,'distance_walked_m':sum(math.dist(p,q) for p,q in zip(points,points[1:]))}],
            'navigation_updates':[],'movement_diagnostics':{'counterflow_recoveries':[]},'passages':[]}


def network():
    return {'nodes':{'in':{'floor':'B1'}},'connectors':{
        'G':{'from_node':'in','kind':'fare_gate','native_lane_specs':[{'entry':[0,0,0]}]}}}


def test_moving_near_an_entry_is_reported_even_without_stationary_episodes():
    r=result([(math.cos(i*.2),math.sin(i*.2)) for i in range(41)])
    report=module.scan(r,network())
    assert report['long_facility_dwell'][0]['duration_s']==39.5
    assert report['long_facility_dwell'][0]['walked_m']>7
    assert not report['connector_stalls']['long_stalls']
    assert 'passed' not in report['connector_stalls']
    assert not report['recurrence_validation']['passed']


def test_occupied_gate_queue_is_not_unused_capacity_failure():
    r=result([(math.cos(i*.2),math.sin(i*.2)) for i in range(41)])
    r['passages']=[{'agent_id':2,'stair_id':'G','entry':0,'exit':40,'arrival':0,'lane':0}]
    assert module.scan(r,network())['recurrence_validation']['passed']


def test_frequent_target_changes_turn_returning_walk_into_recurrence_failure():
    r=result([(10+4*math.cos(i*2*math.pi/30),4*math.sin(i*2*math.pi/30)) for i in range(61)])
    assert module.scan(r,network())['recurrence_validation']['passed']
    r['navigation_updates']=[{'agent_id':1,'time_s':i*.5} for i in range(120)]
    assert not module.scan(r,network())['recurrence_validation']['passed']


def test_returning_walk_is_a_candidate_but_straight_motion_and_wait_are_not():
    circle=[(10+4*math.cos(i*2*math.pi/30),4*math.sin(i*2*math.pi/30)) for i in range(61)]
    assert module.scan(result(circle),network())['loop_candidates']
    assert not module.scan(result([(i,0) for i in range(61)]),network())['loop_candidates']
    assert not module.scan(result(circle,status='waiting'),network())['loop_candidates']


def test_long_exploration_without_discovery_fails_even_with_few_target_changes():
    r=result([(50+20*math.cos(i*2*math.pi/120),20*math.sin(i*2*math.pi/120)) for i in range(131)])
    r['agents'][0]['known_map']={'A':{'cell_first_seen':[[0,0,0]]}}
    r['navigation_updates']=[{'agent_id':1,'time_s':0,'target':'explore:0,0'}]
    assert module.scan(r,network())['recurrence_validation']['long_unproductive_exploration']
    r['agents'][0]['known_map']['A']['cell_first_seen']=[[i,0,i] for i in range(131)]
    assert not module.scan(r,network())['recurrence_validation']['long_unproductive_exploration']
