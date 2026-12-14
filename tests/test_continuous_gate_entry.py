"""실제 200초 정체 좌표에서 개찰구의 연속 진입과 몸 간격을 검사한다."""
import itertools
import json
import math
from pathlib import Path

import jupedsim as jps
import pytest

from persona_evac.integration.station_connectors import compile_network, NativePassage,entry_transition_distance
from persona_evac.integration.station_dynamics import (
    make_simulation,parameters,stair_mouth_lane,portal_entry_clear,start_stair_entry_shadow,
    plan_portal_approach_yield,
    plan_crowd_recovery,
)

CASES=json.loads(Path('tests/fixtures/recorded_gate_clusters_20261112.json').read_text())


def replay(connector,geometry,people,speed=1.):
    sim=make_simulation(geometry);passage=NativePassage(connector,make_simulation,parameters)
    goal=connector['native_lane_specs'][0]['entry'][:2];ids={};entered={};done={};guards=set();goals={};holding={}
    for row in people:
        stage=sim.add_waypoint_stage(goal,.07)
        ids[row['agent_id']]=sim.add_agent(parameters(row['position'],sim.add_journey(jps.JourneyDescription([stage])),stage,speed))
        goals[row['agent_id']]=stage
    minimum=math.inf;last_positions={};stalled={};recovery_after={}
    for tick in range(3000):
        previous={aid:passage.sample(aid)[2] for aid in passage.occupants}
        passage.advance()
        for aid in list(passage.occupants):
            xyz=passage.sample(aid)[2]
            if aid in guards:
                sim.agent(ids[aid]).model.desired_speed=min(1.,math.dist(previous[aid][:2],xyz[:2])/.05)
                if passage.sample(aid)[0]*passage.branches[0]['length']>=entry_transition_distance(connector):
                    sim.mark_agent_for_removal(ids[aid]);guards.remove(aid)
            passage.release_landing(aid)
            if passage.ready(aid):passage.release(aid);done[aid]=tick*.05
        for aid,jid in ids.items():
            if aid in entered:continue
            pos=tuple(sim.agent(jid).position)
            if stair_mouth_lane(connector,pos) is not None and portal_entry_clear(sim,jid,connector,0,continuous=True) and passage.can_enter(0,pos):
                assert passage.enter(aid,0,1.,pos)
                assert passage.sample(aid)[2]==pytest.approx([*pos,4.])
                start_stair_entry_shadow(sim,geometry,jid,connector,0,1.)
                guards.add(aid);entered[aid]=tick*.05;holding.pop(aid,None)
                continue
            if aid in holding:
                target,until=holding[aid]
                if math.dist(pos,target)<.09:
                    if until is None:holding[aid]=(target,tick*.05+1.)
                    elif tick*.05>=until:
                        stage=goals[aid];sim.switch_agent_journey(jid,sim.add_journey(jps.JourneyDescription([stage])),stage)
                        holding.pop(aid);sim.agent(jid).model.desired_speed=speed
                    else:sim.agent(jid).model.desired_speed=0.
                continue
            if aid not in last_positions or math.dist(pos,last_positions[aid])>.15:
                last_positions[aid]=pos;stalled[aid]=tick*.05
            if tick%10==0 and tick*.05-stalled[aid]>.5 and tick*.05>=recovery_after.get(aid,0):
                agent=sim.agent(jid)
                # 기존 국소 보행 복구도 함께 사용한다. 진입 가능한 선두에게 양보를 요구하지 않는다.
                if stair_mouth_lane(connector,pos) is None or not portal_entry_clear(sim,jid,connector,0,continuous=True):
                    active=[sim.agent(j) for i,j in ids.items() if i not in entered]
                    priority=min(active,key=lambda a:(round(math.dist(a.position,goal),3),a.id)).id
                    result=plan_portal_approach_yield(sim,geometry,jid,goal,goals[aid],
                        inactive_ids=[ids[i] for i in entered],approach_radius=1.5,priority_id=priority,yield_self_only=True)
                    if result and result['waypoints']:holding[aid]=(result['waypoints'][0],None)
                    recovery_after[aid]=tick*.05+4.
            if stair_mouth_lane(connector,pos) is not None and portal_entry_clear(sim,jid,connector,0,continuous=True) and passage.can_enter(0,pos):
                assert passage.enter(aid,0,1.,pos)
                assert passage.sample(aid)[2]==pytest.approx([*pos,4.])
                start_stair_entry_shadow(sim,geometry,jid,connector,0,1.);guards.add(aid);entered[aid]=tick*.05
        sim.iterate()
        physical=[(aid,passage.sample(aid)[2][:2] if aid in entered else tuple(sim.agent(jid).position))
                  for aid,jid in ids.items() if aid not in done]
        for (aid,a),(bid,b) in itertools.combinations(physical,2):
            minimum=min(minimum,math.dist(a,b))
            assert math.dist(a,b)>=.436-1e-8,(connector['id'],tick,aid,bid,math.dist(a,b))
        assert len(passage.occupants)<=1
        if len(done)==len(people):break
    return {'gate':connector['id'],'entered':entered,'completed':done,'minimum_gap_m':minimum,
            'last':[(aid,tuple(sim.agent(jid).position),sim.agent(jid).model.desired_speed,aid in holding,
                     stair_mouth_lane(connector,sim.agent(jid).position),portal_entry_clear(sim,jid,connector,0,continuous=True))
                    for aid,jid in ids.items() if aid not in entered]}


def test_recorded_near_mouth_body_can_enter_when_that_gate_is_the_target():
    net=compile_network(json.loads(Path('configs/scenarios/gaehwasan.json').read_text()))
    for gid,aid in [('G_05',187),('G_06',195)]:
        case=next(c for c in CASES if c['gate']==gid)
        from types import SimpleNamespace
        people=[SimpleNamespace(id=p['agent_id'],position=p['position']) for p in case['people']]
        sim=SimpleNamespace(agents=lambda:people,agent=lambda i:next(p for p in people if p.id==i))
        connector=net['connectors'][gid];pos=sim.agent(aid).position
        assert stair_mouth_lane(connector,pos)==0
        assert portal_entry_clear(sim,aid,connector,0,continuous=True)
        passage=NativePassage(connector,make_simulation,parameters)
        assert passage.enter(aid,0,1.,pos)


def shared_replay():
    from shapely.geometry import Point
    from shapely.ops import nearest_points
    net=compile_network(json.loads(Path('configs/scenarios/gaehwasan.json').read_text()))
    geometry=net['geometry']['hall_paid'];sim=make_simulation(geometry)
    out_geometry=net['geometry']['hall'];out=make_simulation(out_geometry)
    gates={g:c for g,c in net['connectors'].items() if c['kind']=='fare_gate'}
    passages={g:NativePassage(c,make_simulation,parameters) for g,c in gates.items()}
    people={p['agent_id']:p for c in CASES for p in c['people']}
    ids={};stages={};entered={};done={};shadows=set();reserved={};outgoing={};holding={};anchors={};since={};retry={}
    for aid,row in people.items():
        connector=gates[row['target']];goal=connector['native_lane_specs'][0]['entry'][:2]
        stage=sim.add_waypoint_stage(goal,.07);stages[aid]=stage
        ids[aid]=sim.add_agent(parameters(row['position'],sim.add_journey(jps.JourneyDescription([stage])),stage,1.))
        anchors[aid]=row['position'];since[aid]=0.
    minimum=math.inf
    for tick in range(4000):
        now=tick*.05
        for gid,passage in passages.items():
            previous={aid:passage.sample(aid)[2] for aid in passage.occupants};passage.advance()
            for aid in list(passage.occupants):
                progress,_,xyz=passage.sample(aid)
                if aid in shadows:
                    sim.agent(ids[aid]).model.desired_speed=min(1.,math.dist(previous[aid][:2],xyz[:2])/.05)
                    if progress*passage.branches[0]['length']>=entry_transition_distance(gates[gid]):
                        sim.mark_agent_for_removal(ids[aid]);shadows.remove(aid)
                dest=gates[gid]['native_lane_specs'][0]['destination'][:2]
                if aid not in reserved and (1-progress)*passage.branches[0]['length']<=1.15:
                    if all(math.dist(dest,a.position)>=.52 for a in out.agents()):
                        stage=out.add_waypoint_stage(dest,.07)
                        reserved[aid]=out.add_agent(parameters(dest,out.add_journey(jps.JourneyDescription([stage])),stage,0.))
                if aid in reserved:passage.release_landing(aid)
                if passage.ready(aid):
                    passage.release(aid);done[aid]=now;outgoing[aid]=reserved.pop(aid)
                    a,b=gates[gid]['native_paths'][0][:2];length=math.dist(a[:2],b[:2])
                    target=tuple(dest[i]+2*(b[i]-a[i])/length for i in (0,1))
                    target=tuple(nearest_points(out_geometry.buffer(-.24),Point(target))[0].coords[0])
                    stage=out.add_waypoint_stage(target,.07)
                    out.switch_agent_journey(outgoing[aid],out.add_journey(jps.JourneyDescription([stage])),stage)
                    out.agent(outgoing[aid]).model.desired_speed=1.
        for aid,row in people.items():
            if aid in entered:continue
            gid=row['target'];connector=gates[gid];passage=passages[gid];jid=ids[aid]
            goal=connector['native_lane_specs'][0]['entry'][:2];pos=tuple(sim.agent(jid).position)
            if stair_mouth_lane(connector,pos) is not None and portal_entry_clear(sim,jid,connector,0,continuous=True) and passage.can_enter(0,pos):
                assert passage.enter(aid,0,1.,pos)
                assert passage.sample(aid)[2]==pytest.approx([*pos,4.])
                start_stair_entry_shadow(sim,geometry,jid,connector,0,1.);shadows.add(aid);entered[aid]=now
                holding.pop(aid,None);continue
            if aid in holding:
                target,deadline=holding[aid]
                if math.dist(pos,target)<.09:
                    if deadline is None:holding[aid]=(target,now+1.)
                    elif now>=deadline:
                        stage=stages[aid];sim.switch_agent_journey(jid,sim.add_journey(jps.JourneyDescription([stage])),stage)
                        sim.agent(jid).model.desired_speed=1.;holding.pop(aid)
                    else:sim.agent(jid).model.desired_speed=0.
                elif now-retry[aid]>3.:
                    holding.pop(aid);stage=stages[aid]
                    sim.switch_agent_journey(jid,sim.add_journey(jps.JourneyDescription([stage])),stage)
                    sim.agent(jid).model.desired_speed=1.
                continue
            if math.dist(pos,anchors[aid])>.15:anchors[aid]=pos;since[aid]=now
            if tick%10 or now-since[aid]<.5 or now<retry.get(aid,0)+1.:continue
            r={'jid':jid,'pos':pos,'goal':goal,'goal_stage':stages[aid],'portal_kind':'fare_gate','goal_is_portal':True,'stall_since':since[aid]}
            points,merge=plan_crowd_recovery(sim,geometry,r,inactive_ids=[ids[i] for i in entered],now=now)
            if points:
                if merge:holding[aid]=(points[0],None)
                retry[aid]=now
        sim.iterate();out.iterate()
        physical=[]
        for aid,row in people.items():
            if aid in outgoing:physical.append((aid,tuple(out.agent(outgoing[aid]).position)))
            elif aid in done:continue
            elif aid in entered:physical.append((aid,passages[row['target']].sample(aid)[2][:2]))
            else:physical.append((aid,tuple(sim.agent(ids[aid]).position)))
        for (aid,a),(bid,b) in itertools.combinations(physical,2):
            distance=math.dist(a,b);minimum=min(minimum,distance)
            assert distance>=.436-1e-8,(tick,aid,bid,distance)
        for aid in list(outgoing):
            dest=gates[people[aid]['target']]['native_lane_specs'][0]['destination'][:2]
            if math.dist(out.agent(outgoing[aid]).position,dest)>1.:
                out.mark_agent_for_removal(outgoing.pop(aid))
        if len(done)==len(people):break
    return {'count':len(people),'completed':done,'entered':entered,'minimum_gap_m':minimum,
            'remaining':{aid:row['target'] for aid,row in people.items() if aid not in done}}


def test_actual_gate_cluster_with_recorded_targets_and_receiving_floor(record_property):
    report=shared_replay();record_property('shared_replay',json.dumps(report))
    assert len(report['completed'])==report['count'],report


@pytest.mark.parametrize('speed',[.8,1.2])
def test_every_gate_accepts_a_real_queue_from_the_upstream_mouth(record_property,speed):
    net=compile_network(json.loads(Path('configs/scenarios/gaehwasan.json').read_text()));reports=[]
    for connector in net['connectors'].values():
        if connector['kind']!='fare_gate':continue
        a,b=connector['native_paths'][0][:2];length=math.dist(a[:2],b[:2])
        people=[{'agent_id':j+1,'position':[a[i]-(.25+j*.45)*(b[i]-a[i])/length for i in (0,1)]} for j in range(3)]
        report=replay(connector,net['geometry']['hall_paid'],people,speed)
        assert len(report['completed'])==3,report
        assert max(report['completed'].values())<15,report
        reports.append(report)
    record_property('all_gate_replays',json.dumps(reports))


def test_occupied_outlet_keeps_gate_capacity_and_never_walks_backwards():
    net=compile_network(json.loads(Path('configs/scenarios/gaehwasan.json').read_text()))
    for connector in net['connectors'].values():
        if connector['kind']!='fare_gate':continue
        a,b=connector['native_paths'][0][:2];length=math.dist(a[:2],b[:2])
        pos=tuple(a[i]-.25*(b[i]-a[i])/length for i in (0,1))
        passage=NativePassage(connector,make_simulation,parameters)
        assert passage.enter(1,0,1.,pos)
        previous=0.
        for _ in range(240):
            passage.advance();progress=passage.sample(1)[0]
            assert progress>=previous-1e-6
            previous=progress
        assert not passage.ready(1)
        assert not passage.can_enter(0,pos)
        assert passage.sample(1)[0]>.5
        for _ in range(100):
            passage.release_landing(1);passage.advance()
            if passage.ready(1):break
        assert passage.ready(1)


def test_every_gate_checks_both_mouth_edges_and_still_blocks_a_person_ahead():
    from types import SimpleNamespace
    net=compile_network(json.loads(Path('configs/scenarios/gaehwasan.json').read_text()))
    for connector in net['connectors'].values():
        if connector['kind']!='fare_gate':continue
        a,b=connector['native_paths'][0][:2];length=math.dist(a[:2],b[:2])
        axis=[(b[i]-a[i])/length for i in (0,1)];normal=[-axis[1],axis[0]]
        for side in (-1,1):
            lateral=side*(connector['width_m']/2-.22-.001)
            pos=tuple(a[i]-.25*axis[i]+lateral*normal[i] for i in (0,1))
            passage=NativePassage(connector,make_simulation,parameters)
            assert stair_mouth_lane(connector,pos)==0
            assert passage.enter(1,0,1.,pos)
            assert passage.sample(1)[2]==pytest.approx([*pos,4.])
        actors=[SimpleNamespace(id=1,position=tuple(a[:2])),
                SimpleNamespace(id=2,position=tuple(a[i]+.45*axis[i] for i in (0,1)))]
        sim=SimpleNamespace(agents=lambda:actors,agent=lambda i:actors[i-1])
        assert not portal_entry_clear(sim,1,connector,0,continuous=True)
        actors[1].position=tuple(a[i]-.45*axis[i] for i in (0,1))
        assert portal_entry_clear(sim,1,connector,0,continuous=True)
