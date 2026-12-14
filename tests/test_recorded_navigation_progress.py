from copy import deepcopy
import json
from pathlib import Path
import pytest
from persona_evac.integration.private_strategy import resolve_private
from persona_evac.integration.navigation_progress import ExplorationProgress

DATA=json.loads(Path('tests/fixtures/recorded_additional_navigation.json').read_text(encoding='utf-8'))


def replay(rows,stable):
    current=None;commitment=None;switches=0;history=[]
    for row in rows:
        o=deepcopy(row['observation']);o['profile']={'traits':row['traits']}
        if current is not None:o['current_target']=current
        if stable and commitment:
            option=next((p for p in o['options'] if p['id']==current),None)
            if option and option['distance_m']<commitment['best_distance_m']-.15:
                commitment.update(best_distance_m=option['distance_m'],progress_at_s=o['time_s'])
            o['route_commitment']=dict(commitment)
        target,costs=resolve_private(o,row['choice'])
        if current and current!=target:switches+=1
        if target!=current:
            option=next(p for p in o['options'] if p['id']==target)
            commitment={'target':target,'since_s':o['time_s'],'progress_at_s':o['time_s'],
                        'best_distance_m':option['distance_m'],'hazard':option.get('hazard') or {}}
        current=target;history.append((o['time_s'],target))
    return switches,history


@pytest.mark.parametrize('aid',sorted(DATA['gate_decisions']))
def test_recorded_gate_observations_have_fewer_goal_changes_with_commitment(aid,record_property):
    rows=DATA['gate_decisions'][aid]
    before,_=replay(rows,False);after,history=replay(rows,True)
    record_property('gate_replay',json.dumps({'agent_id':aid,'before':before,'after':after,'history':history}))
    assert after<before,(aid,before,after)


@pytest.mark.parametrize('case',DATA['return_walks'],ids=lambda c:str(c['agent_id']))
def test_actual_return_walk_is_detected_without_new_observation_regions(case,record_property):
    progress=ExplorationProgress();points=[(x*2,y*2) for x,y in case['known_tiles']];detected=None
    for sample in case['samples']:
        state=progress.observe('A',points,[],sample['time_s'],sample['position'],sample['walked_m'])
        if state['cycle_detected'] and detected is None:detected=sample['time_s']
    record_property('return_detection',json.dumps({'agent_id':case['agent_id'],'detected_s':detected}))
    assert detected is not None
    assert not progress.allows_frontier('A',case['samples'][-1]['position'])
