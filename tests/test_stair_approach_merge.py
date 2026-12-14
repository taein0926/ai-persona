"""실제 계단 앞 3인 교착을 같은 보행 엔진·진입점·몸 크기로 재현한다."""
import itertools
import json
import math
from collections import deque
from pathlib import Path
from types import SimpleNamespace

import jupedsim as jps
import pytest
from shapely.geometry import Point

from persona_evac.integration.personal_space import OccludedSensor
from persona_evac.integration.private_agents import PrivateController
from persona_evac.integration.station_connectors import compile_network, NativePassage
from persona_evac.integration.station_dynamics import (
    make_simulation, parameters, plan_crowd_recovery, plan_yield,
    visible_motion_target, update_stall_state, append_motion_sample, portal_entry_clear,
    recovery_wait_s,
)

CASE = json.loads(Path('tests/fixtures/recorded_stair_merge.json').read_bytes())


def replay(*, legacy=False, smoke=.12, speed_factor=1., reverse_order=False, case=CASE, navigation=False, recovery_cooldown_s=None):
    CASE=case
    network = compile_network(json.loads(Path('configs/scenarios/gaehwasan.json').read_bytes()))
    connector = network['connectors'][CASE['connector']]
    connector['entry_lane_numbers']=list(range(len(connector['native_lane_specs'])))
    goal = tuple(connector['native_lane_specs'][CASE['lane']]['entry'][:2])
    assert goal == tuple(CASE['goal'])
    geometry = network['geometry'][CASE['area']]
    sim = make_simulation(geometry)
    passage = NativePassage(connector, make_simulation, parameters)
    runtime, entered, completed, recoveries = {}, {}, {}, []
    last_entry = -math.inf
    people = list(reversed(CASE['people'])) if reverse_order else CASE['people']
    lanes=[]
    for spec in connector['native_lane_specs']:
        p=tuple(spec['entry'][:2]);s=sim.add_waypoint_stage(p,.07)
        lanes.append((sim.add_journey(jps.JourneyDescription([s])),s,p))
    for index, person in enumerate(people):
        aid = index + 101 if reverse_order else person['agent_id']
        speed = person['speed_mps'] * speed_factor
        own_goal=tuple(connector['native_lane_specs'][person.get('lane',CASE['lane'])]['entry'][:2])
        stage = sim.add_waypoint_stage(own_goal, .07)
        jid = sim.add_agent(parameters(tuple(person['position']), sim.add_journey(jps.JourneyDescription([stage])), stage, speed))
        runtime[aid] = {'agent': {'agent_id': aid,'stair_wait_s':0.,'desired_speed_mps':speed}, 'jid': jid, 'area': CASE['area'], 'floor': CASE['floor'],
                        'phase': 'walking', 'pos': tuple(person['position']), 'goal': own_goal, 'goal_stage': stage,
                        'goal_is_portal': True, 'passing': False, 'target': CASE['connector'],
                        'stall_origin': tuple(person['position']), 'stall_since': 0., 'yield_after': 0.,
                        'speed': speed, 'entry_lane':person.get('lane',CASE['lane']), 'local_replan_after':1e9,
                        'portal_kind':connector.get('kind')}
    class Smoke:
        def sample(self, *args):
            return {'extinction_per_m': smoke, 'temperature_c': 24}
    controller = PrivateController.__new__(PrivateController)
    controller.runtime = runtime
    controller.areas = {CASE['area']: {'geometry': geometry, 'sim': sim,'lanes':{CASE['connector']:lanes}}}
    controller.stairs={CASE['connector']:connector}
    controller.local_geom_cache = {}
    controller.sensor = OccludedSensor(controller.areas, {}, {}, Smoke())
    controller.minds = {aid: SimpleNamespace(pending=set(),failed_lanes={},space=SimpleNamespace(
        record=lambda *args: 'local_view',last_visible_people=[])) for aid in runtime}
    controller.observation=lambda *args,**kwargs:{'options':[{'id':CASE['connector'],'kind':'up_stair',
        'position':goal,'path':[goal]}]}
    minimum = math.inf
    for tick in range(1200 if not legacy else 400):
        now = tick * .05
        for aid in list(passage.occupants):
            progress, _, _ = passage.sample(aid)
            if (1-progress)*connector['length_m'] <= 1.15:
                passage.release_landing(aid)
        passage.advance()
        for aid in list(passage.occupants):
            progress, _, _ = passage.sample(aid)
            r = runtime[aid]
            if not r.get('guard_removed') and progress*connector['length_m'] >= .52:
                sim.mark_agent_for_removal(r['jid'])
                r['guard_removed'] = True
            if passage.ready(aid):
                passage.release(aid)
                r['phase'] = 'evacuated'
                completed[aid] = now
        for r in runtime.values():
            if (r['phase'] == 'walking' and math.dist(r['pos'], r['goal']) < .1
                    and portal_entry_clear(sim, r['jid'], connector, r['entry_lane'])):
                r.update(phase='queueing', arrived_at=now)
        waiting = sorted((r for r in runtime.values() if r['phase'] == 'queueing'),
                         key=lambda r: (r['arrived_at'], r['agent']['agent_id']))
        for r in waiting:
            if now + 1e-8 < last_entry + 1 / connector['entry_rate_per_s']:
                break
            if not passage.can_enter(r['entry_lane']) or not portal_entry_clear(sim, r['jid'], connector, r['entry_lane']):
                continue
            aid = r['agent']['agent_id']
            assert passage.enter(aid, r['entry_lane'], connector['speed_mps'])
            assert math.dist((*r['pos'], connector['native_lane_specs'][r['entry_lane']]['entry'][2]), passage.sample(aid)[2]) < .1
            sim.agent(r['jid']).model.desired_speed = 0.
            r['phase'] = 'on_stairs'
            entered[aid] = last_entry = now
            break
        active = [r for r in runtime.values() if r['phase'] in {'walking', 'queueing'}]
        before = {r['agent']['agent_id']: tuple(sim.agent(r['jid']).position) for r in active}
        for r in active:
            r['pos'] = before[r['agent']['agent_id']]
            if navigation:
                controller.record_portal_progress(r,now)
                if not r['passing'] and tick%10==0:
                    controller.minds[r['agent']['agent_id']].space.last_visible_people=[
                        {'id':other['agent']['agent_id'],'position':other['pos'],'area':CASE['area']}
                        for other in active if other is not r and controller.sensor.visible(
                            r['area'],r['floor'],r['pos'],other['pos'],now)]
                    controller.update_navigation(r,now)
            if r['phase'] == 'queueing':
                sim.agent(r['jid']).model.desired_speed = 0.
                continue
            assert visible_motion_target(sim, r, controller.sensor, now)
            sim.agent(r['jid']).model.desired_speed = 0. if r.get('yield_holding') else r['speed']
            if tick % 10:
                continue
            update_stall_state(r, now)
            if r['passing'] or now-r['stall_since'] <= recovery_wait_s(r) or now < r['yield_after']:
                continue
            helper, view = controller.visible_helper(r, now)
            inactive = {q['jid'] for q in runtime.values() if q['phase'] in {'on_stairs', 'evacuated'}}
            if legacy:
                points = plan_yield(helper, view, r['jid'], goal, r['goal_stage'], inactive)
            else:
                points, _ = plan_crowd_recovery(helper, view, r, inactive)
            if points:
                recoveries.append({'agent_id': r['agent']['agent_id'], 'time_s': now, 'waypoints': points})
                r.update(passing=True, manoeuvre_waypoints=helper.waypoint_positions,
                         yield_after=now+(recovery_cooldown_s if recovery_cooldown_s is not None else (1 if r.get('portal_kind')=='fare_gate' else 4)), stall_origin=r['pos'], stall_since=now)
        sim.iterate()
        physical = []
        for r in active:
            aid = r['agent']['agent_id']
            pos = tuple(sim.agent(r['jid']).position)
            assert geometry.covers(Point(pos))
            assert math.dist(before[aid], pos) <= r['speed']*.05+.001
            r['pos'] = pos
            # 실제 시뮬레이션과 같은 이동 표본·정체 감지를 사용한다.
            r.setdefault('motion_samples', deque(maxlen=21))
            append_motion_sample(r, now+.05, pos)
            physical.append((aid, (*pos, connector['native_lane_specs'][r['entry_lane']]['entry'][2])))
        physical.extend((aid, tuple(passage.sample(aid)[2])) for aid in passage.occupants)
        for (aid, a), (bid, b) in itertools.combinations(physical, 2):
            distance = math.dist(a, b)
            minimum = min(minimum, distance)
            assert distance >= .43, repr((aid, bid, now, distance, runtime[aid]['phase'], runtime[bid]['phase'], a, b))
        if len(completed) == len(people):
            break
    return {'entered': entered, 'completed': completed, 'recoveries': recoveries, 'minimum_distance_m': minimum,
            'remaining': {aid: {key: r.get(key) for key in ('phase', 'pos', 'passing', 'manoeuvre_cancel_reason')}
                          for aid, r in runtime.items() if r['phase'] != 'evacuated'}}


def test_previous_stair_branch_reproduces_the_recorded_three_person_deadlock():
    result = replay(legacy=True)
    assert not result['entered'] and not result['recoveries'], result


@pytest.mark.parametrize('smoke,speed_factor,reverse_order', [
    (.12, 1., False), (.12, .8, True), (.12, 1.2, False), (.12, 1., True), (2., .8, True)])
def test_recorded_stair_merge_clears_without_overlap_or_position_jumps(smoke, speed_factor, reverse_order, record_property):
    result = replay(smoke=smoke, speed_factor=speed_factor, reverse_order=reverse_order)
    record_property('replay', json.dumps(result, ensure_ascii=False))
    assert len(result['entered']) == 3 and max(result['entered'].values()) < 20, result
    assert len(result['completed']) == 3 and max(result['completed'].values()) < 60, result
    assert result['recoveries'] and result['minimum_distance_m'] >= .43


@pytest.mark.parametrize('speed_factor,reverse_order',[(1.,False),(.8,True),(1.2,False)])
def test_recorded_northwest_crowd_clears_with_real_navigation(speed_factor,reverse_order,record_property):
    case=json.loads(Path('tests/fixtures/recorded_northwest_merge.json').read_bytes())
    result=replay(case=case,navigation=True,speed_factor=speed_factor,reverse_order=reverse_order)
    record_property('replay',json.dumps(result,ensure_ascii=False))
    assert len(result['entered'])==len(case['people']),result
    assert max(result['entered'].values())<30,result
    assert len(result['completed'])==len(case['people']),result


def test_failed_portal_yield_uses_a_different_waypoint_at_the_same_position():
    network=compile_network(json.loads(Path('configs/scenarios/gaehwasan.json').read_bytes()))
    geometry=network['geometry'][CASE['area']]
    sim=make_simulation(geometry);goal=tuple(CASE['goal']);records=[]
    for p in CASE['people']:
        stage=sim.add_waypoint_stage(goal,.07)
        jid=sim.add_agent(parameters(tuple(p['position']),sim.add_journey(jps.JourneyDescription([stage])),stage,1.))
        records.append({'jid':jid,'goal':goal,'pos':tuple(p['position']),
                        'goal_stage':stage,'goal_is_portal':True})
    first=next((r for r in records if plan_crowd_recovery(sim,geometry,r)[0]),None)
    assert first is not None
    points,_=plan_crowd_recovery(sim,geometry,first)
    first['failed_manoeuvres']=[{'origin':first['pos'],'goal':goal,'waypoint':points[0]}]
    retry,_=plan_crowd_recovery(sim,geometry,first)
    assert not retry or math.dist(retry[0],points[0])>=.2


@pytest.mark.parametrize('speed_factor,reverse_order',[(1.,False),(.8,True),(1.2,False)])
def test_recorded_gate_crowd_does_not_repeat_yield_for_forty_seconds(speed_factor,reverse_order,record_property):
    case=json.loads(Path('tests/fixtures/recorded_gate_crowd.json').read_bytes())
    result=replay(case=case,navigation=True,speed_factor=speed_factor,reverse_order=reverse_order)
    record_property('replay',json.dumps(result,ensure_ascii=False))
    assert len(result['entered'])==7 and max(result['entered'].values())<30,result
    assert len(result['completed'])==7 and result['minimum_distance_m']>=.43,result
