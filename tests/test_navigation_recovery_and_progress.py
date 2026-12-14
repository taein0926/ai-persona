from copy import deepcopy
import math
from types import SimpleNamespace

import jupedsim as jps
from shapely.geometry import box
from persona_evac.integration.navigation_progress import ExplorationProgress,gate_choice
from persona_evac.integration.personal_space import PersonalSpace,OccludedSensor,cell_pos,smoke_label,heat_label
from persona_evac.integration.private_agents import PrivateController,PrivateMind
from persona_evac.integration.station_dynamics import make_simulation,parameters


def test_gate_commitment_keeps_small_changes_but_releases_new_danger_and_real_stalls():
    options=[{'id':'G1','kind':'fare_gate','state_is_current':True,'hazard':{'smoke':'light','heat':'normal'}},
             {'id':'G2','kind':'fare_gate','state_is_current':True,'hazard':{'smoke':'light','heat':'normal'}}]
    o={'time_s':2,'current_target':'G1','options':options,'route_commitment':{'target':'G1','since_s':0,
       'progress_at_s':1,'hazard':{'smoke':'light','heat':'normal'}}}
    rows=[{'target_id':'G1','score':5},{'target_id':'G2','score':4}]
    assert gate_choice(o,rows,'G2')=='G1'
    o['time_s']=6;o['route_commitment']['progress_at_s']=5
    assert gate_choice(o,rows,'G2')=='G1'
    rows[1]['score']=0
    assert gate_choice(o,rows,'G2')=='G2'
    o['time_s']=2;options[0]['hazard']['smoke']='opaque'
    assert gate_choice(o,rows,'G2')=='G2'
    options[0]['hazard']['smoke']='light';o['route_commitment']['blocked']=True
    assert gate_choice(o,rows,'G2')=='G2'
    o['route_commitment']['blocked']=False;o['time_s']=10
    assert gate_choice(o,rows,'G2')=='G2'
    o['options']=options[1:]
    assert gate_choice(o,rows,'G2')=='G2'


def test_unknown_heat_of_a_distant_gate_does_not_win_by_being_treated_as_cool():
    from persona_evac.integration.private_strategy import resolve_private
    traits={k:{'level':'normal'} for k in ('crowd_avoidance','waiting_patience','risk_avoidance','exploration')}
    base={'kind':'fare_gate','state_is_current':True,'visible_people':0,'walking_s':1.,'observation_ids':[]}
    o={'profile':{'traits':traits},'current_target':'near','local_hazard':{'smoke':'dense','heat':'hot'},
       'queue_wait_s':0,'memory':[],'options':[{**base,'id':'near','hazard':{'smoke':'dense','heat':'hot'}},
            {**base,'id':'far','hazard':{'smoke':'dense','heat':'unknown'}}]}
    choice={'priority':'risk','movement':'continue','memory':[]}
    target,rows=resolve_private(o,choice)
    assert target=='near'
    assert rows[1]['unknown_heat_cost']>0


def test_exploration_return_is_not_reset_by_finer_grid_names_and_new_knowledge_reopens_it():
    progress=ExplorationProgress();known=[(x,y) for x in range(0,8,2) for y in range(0,8,2)]
    path=[(0,0),(5,0),(5,5),(0,5),(0,0)]
    for i,p in enumerate(path):state=progress.observe('A',known,[],i*10,p,i*5)
    assert state['cycle_detected'] and not progress.allows_frontier('A',(0.5,.5))
    epoch=progress.epochs['A']
    progress.observe('A',known+[(.5,.5),(1.5,1.5)],[],41,(0,0),20)
    assert progress.epochs['A']==epoch and not progress.allows_frontier('A',(.5,.5))
    assert progress.allows_frontier('A',(20,0))
    for now in range(42,202):progress.observe('A',known,[],now,(0,0),20)
    assert not progress.allows_frontier('A',(5,5))
    progress.observe('A',known,['newly_seen_exit'],202,(0,0),20)
    assert progress.epochs['A']>epoch and progress.allows_frontier('A',(.5,.5))


def test_personal_map_does_not_bear_toward_a_permanently_blocked_stair_or_readd_a_cycled_target():
    space=PersonalSpace({'uuid':'loop','province':'부산'});m=space.map_for('A')
    m['adaptive']=True;m['cells']={(1.,0.),(0.,1.)};m['fine_cells']=set(m['cells'])
    m['cell_first_seen']={k:0 for k in m['cells']};space.current_origin_links=list(m['cells'])
    space.landmarks={'closed':{'area':'A','position':[10,0],'current_state':{'entry_blocked':True}}}
    options=space.options('A',(0,0),1.,1)
    assert options and all(o['remembered_bearing_progress_m']==0 for o in options)
    progress=space.exploration_progress;progress.cycle_epochs['A']=progress.epochs['A']
    progress.trail.extend([(0,'A',cell_pos(k),0,progress.epochs['A']) for k in m['cells']])
    progress.epoch_walk_points['A'].extend(cell_pos(k) for k in m['cells'])
    assert not space.options('A',(0,0),1.,20,'explore:1.0,0.0')


def make_controller(fire=None,pos=(3.,3.)):
    geometry=box(0,0,12,8);sim=make_simulation(geometry);stage=sim.add_waypoint_stage(pos,.08)
    jid=sim.add_agent(parameters(pos,sim.add_journey(jps.JourneyDescription([stage])),stage,1.1))
    agent={'agent_id':1,'persona':{'uuid':'recovery','province':'부산'},'desired_speed_mps':1.1,
           'distance_walked_m':0.,'stair_wait_s':0.,'decision_wait_s':0.}
    profile={'traits':{k:{'level':'normal'} for k in ('crowd_avoidance','waiting_patience','risk_avoidance','exploration')}}
    ctl=PrivateController.__new__(PrivateController);ctl.areas={'A':{'geometry':geometry,'sim':sim}}
    ctl.stairs={};ctl.nodes={};ctl.fire=fire;ctl.sensor=OccludedSensor(ctl.areas,{}, {},fire)
    ctl.minds={1:PrivateMind(agent,profile)};ctl.navigation_updates=[];ctl.policy_versions={}
    r={'agent':agent,'jid':jid,'pos':pos,'goal':pos,'area':'A','floor':'B2','target':'explore:none','phase':'walking',
       'goal_is_portal':False,'passing':False,'stall_since':0,'wait_streak':0}
    def observation(*args,**kwargs):
        return {'agent_id':1,'time_s':0,'current_target':r['target'],'profile':profile,'local_hazard':ctl.minds[1].space.last_risk,
                'options':[],'memory':[],'observations':[],'queue_wait_s':0}
    ctl.observation=observation
    return ctl,sim,r


def test_exhausted_clear_map_wait_is_explicit_and_resumes_when_a_route_is_observed():
    ctl,sim,r=make_controller();ctl.update_navigation(r,0)
    assert r['navigation_blocked']=='observed_routes_exhausted_wait'
    assert r['agent']['observed_route_waits'][0]['reason']=='no_unvisited_observed_route'
    observation=ctl.observation()
    observation['options']=[{'id':'new_route','kind':'frontier','position':[5,3],'path':[[5,3]],
        'arrival_radius_m':.4,'walking_s':2,'visible_people':None,'hazard':None,'state_is_current':False,
        'observation_ids':[],'novelty':1,'visited':0}]
    ctl.observation=lambda *args,**kwargs:observation
    ctl.update_navigation(r,1)
    assert r['navigation_blocked'] is None and 'observed_route_wait' not in r
    assert r['agent']['observed_route_waits'][0]['end_s']==1
    for _ in range(25):sim.iterate()
    assert sim.agent(r['jid']).position[0]>4.


def test_exhausted_hazardous_map_relocates_to_a_visible_better_refuge_without_exit_knowledge():
    class Fire:
        def sample(self,floor,pos,now):
            return {'extinction_per_m':.8 if pos[0]<4 else .01,'temperature_c':25}
    ctl,sim,r=make_controller(Fire());space=ctl.minds[1].space
    for tick in range(70):
        r['pos']=tuple(sim.agent(r['jid']).position);raw=ctl.sensor.physical('B2',r['pos'],tick*.05)
        space.last_risk={'smoke':smoke_label(raw['extinction_per_m']),'heat':heat_label(raw['temperature_c'])}
        if tick%10==0:ctl.update_navigation(r,tick*.05)
        sim.agent(r['jid']).model.desired_speed=0 if r.get('navigation_blocked') else 1.1
        before=sim.agent(r['jid']).position;sim.iterate();r['agent']['distance_walked_m']+=math.dist(before,sim.agent(r['jid']).position)
    assert sim.agent(r['jid']).position[0]>=4.
    assert any(o['kind']=='observed_refuge_selected' for o in space.observations)
    assert not space.landmarks


def test_generic_empty_candidate_rescans_without_turning_already_seen_space_into_new_frontiers():
    sensor=OccludedSensor({'A':{'geometry':box(0,0,12,8)}}, {},{})
    space=PersonalSpace({'uuid':'exhausted'});m=space.map_for('A')
    r={'area':'A','floor':'B2','pos':(6,4),'phase':'walking'}
    sensor.sense(space,r,{1:r},0)
    # 같은 공간의 모든 실제 관측 경계를 이미 방문한 상태를 만든다.
    for k in list(m['cells']):space.mark_frontier_reached('A',cell_pos(k),.1)
    m['continuous_cells']=set();m['continuous_frontiers']=set()
    sensor.sense(space,r,{1:r},2.1)
    assert m['local_rescan_after_s']>=4
    assert not m['continuous_frontiers']


def test_emergency_ascent_ignores_generated_gate_nodes_not_in_original_fire_config():
    ctl,sim,r=make_controller();ctl.physical_config={'navigation':{'emergency_stair_egress':True},'nodes':{}}
    ctl.stairs={'G_01':{'kind':'fare_gate','from_node':'G_01_in'}}
    assert not ctl.emergency_ascent(r,ctl.minds[1],1)
