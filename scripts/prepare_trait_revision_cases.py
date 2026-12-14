"""응답을 보기 전에 실제 갈등 장면과 별도 합성 통제 장면을 확정한다."""
from copy import deepcopy
import json
from pathlib import Path

from extract_decision_scenes import analyze, TRAITS, digest
from persona_evac.integration.private_strategy import resolve_private
from persona_evac.llm.ollama import atomic_json

ROOT = Path('output/analysis/trait_revision/20261104')


def cost_span(o, trait):
    vectors = []
    for level in ('low', 'high'):
        changed = deepcopy(o)
        changed['profile']['traits'][trait]['level'] = level
        _, rows = resolve_private(changed, {'priority': 'environment', 'memory': [], 'movement': 'continue'})
        vectors.append([r['score'] for r in rows])
    delta = [b-a for a, b in zip(*vectors)]
    return max(delta)-min(delta) if delta else 0


def synthetic(trait, ordinal, **values):
    aid = 2000 + list(TRAITS).index(trait)*10 + ordinal
    options = [{'id': f'L{i+1}', 'kind': 'up_stair', 'walking_s': walk, 'visible_people': 0,
                'hazard': {'smoke': 'clear', 'heat': 'normal'}, 'past_state': None,
                'state_is_current': True, 'age_s': 0, 'observation_ids': [f'O{i+1}'],
                'novelty': 0, 'visited': 0, 'known_to_floor': 'B1', 'observed_flow': None}
               for i, walk in enumerate(values['walking'])]
    memory = [{'id': 'M1', 'action': 'navigate', 'stair_id': 'L1', 'elapsed_s': 20,
               'walked_m': 10, 'waited_s': 0, 'stalled_s': 0, 'result': 'advanced'}]
    o = {'agent_id': aid, 'time_s': 60, 'events': ['new_route'], 'floor': 'B2', 'phase': 'walking',
         'profile': {'traits': {t: {'level': 'normal'} for t in [*TRAITS, 'overtaking_tendency']}},
         'familiarity': {'level': 'familiar'}, 'current_target': 'L1', 'memory': memory,
         'options': options, 'local_hazard': {'smoke': 'clear', 'heat': 'normal'}, 'queue_wait_s': 0,
         'allowed_movements': ['continue', 'hurry'], 'wait_context_observed': False,
         'private_knowledge': {'known_landmarks': [], 'local_ids': {}}, 'front_observation': {}}
    if trait == 'risk_avoidance':
        options[0]['hazard']['smoke'] = values['smoke']
        o['events'] = ['risk_changed']
    elif trait == 'crowd_avoidance':
        options[0]['visible_people'] = values['people']
    elif trait == 'exploration':
        options[1].update(kind='frontier', novelty=1, known_to_floor=None, state_is_current=False,
                          age_s=None, hazard=None, visible_people=None)
    elif trait == 'social_following':
        for i, option in enumerate(options):
            option['observed_flow'] = {'source': 'own_observed_movement', 'observed_at_s': 60,
                                       'strength': values['flow'] if i else 0, 'observation_id': f'O{i+1}'}
    elif trait == 'waiting_patience':
        wait = values['wait']
        o.update(phase='queueing', queue_wait_s=wait, events=['queue_delayed'],
                 wait_context_observed=True, allowed_movements=['continue', 'hurry', 'wait'])
        memory.append({'id': 'M2', 'action': 'continue', 'stair_id': 'L1', 'elapsed_s': wait,
                       'walked_m': 0, 'waited_s': wait, 'stalled_s': wait, 'result': 'still_blocked'})
    o['observations'] = [{'id': f'O{i+1}', 'time_s': 60, 'kind': 'controlled_route_observation',
                         'source': 'synthetic_control', 'route_id': p['id'],
                         'perceived_state': {'people': p['visible_people'], 'hazard': p['hazard']}}
                        for i, p in enumerate(options)]
    return {'case_id': f'S_{trait}_{ordinal}', 'origin': 'synthetic_control', 'trait': trait,
            'description': '별도 합성 통제 장면: 실측·FDS·기존 대피 실행에서 관측한 장면이 아님',
            'parameters': values, 'observation': o, 'observation_sha256': digest(o)}


def main():
    source = Path('output/gaehwasan/results.json')
    raw = source.read_bytes()
    import hashlib
    sha = hashlib.sha256(raw).hexdigest()
    data = json.loads(raw)
    _, scenes, _ = analyze(data)
    cases, selection = [], {}
    for trait in TRAITS:
        pool = []
        for s in scenes:
            match = s['matches'].get(trait, {})
            o = data['decisions'][s['decision_index']]['observation']
            if match.get('role') != 'candidate' or match['rank'] < 2:
                continue
            if trait == 'waiting_patience' and o['queue_wait_s'] < 3:
                continue
            span = cost_span(o, trait)
            if span > .001:
                pool.append((span, s))
        pool.sort(key=lambda item: (-item[0], item[1]['time_s'], item[1]['decision_index']))
        agents, chosen = set(), []
        for span, s in pool:
            if s['agent_id'] in agents:
                continue
            agents.add(s['agent_id'])
            chosen.append((span, s))
            if len(chosen) == 4:
                break
        selection[trait] = {'eligible': len(pool), 'selected': len(chosen)}
        for span, s in chosen:
            d = data['decisions'][s['decision_index']]
            cases.append({'case_id': f"R_{trait}_{s['scene_id']}", 'origin': 'recorded', 'trait': trait,
                          'source_scene_id': s['scene_id'], 'source_decision_index': s['decision_index'],
                          'description': s['matches'][trait]['reason'], 'selection_cost_span': span,
                          'observation': d['observation'], 'observation_sha256': digest(d['observation']),
                          'original_saved_choice': d['model_choice'], 'original_saved_target': d['final_target']})
    designs = {
        'risk_avoidance': [{'walking': [5, 32], 'smoke': 'dense'}, {'walking': [12, 22], 'smoke': 'light'}],
        'crowd_avoidance': [{'walking': [5, 18], 'people': 9}, {'walking': [5, 20], 'people': 12}],
        'exploration': [{'walking': [20, 10]}, {'walking': [28, 16]}],
        'social_following': [{'walking': [8, 18], 'flow': 1}, {'walking': [8, 12], 'flow': .7}],
        'waiting_patience': [{'walking': [5, 15], 'wait': 5}, {'walking': [5, 28], 'wait': 10}, {'walking': [5, 40], 'wait': 18}],
    }
    for trait, designs_for_trait in designs.items():
        cases.extend(synthetic(trait, i+1, **values) for i, values in enumerate(designs_for_trait))
    destination = ROOT / 'cases.json'
    if destination.exists():
        raise ValueError('확정한 표본을 덮어쓰지 않습니다.')
    atomic_json(destination, {'source': {'path': str(source), 'sha256': sha}, 'selection': selection,
        'method': '실제 장면은 관측 대비가 있는 후보 중 성향 변경에 따른 상대비용 변화량 순으로 개인당 하나, 성향당 최대 4개. 목표 변경 여부나 LLM 응답을 선정에 사용하지 않음.',
        'limitations': ['의도적으로 선택 갈등을 강화한 진단 표본이며 실제 전체 대피의 변화율로 일반화할 수 없음.',
                       '합성 장면은 실제 결과와 분리 집계하며 시간·인원·위험 조건은 모델 가정임.'],
        'cases': cases})
    print(json.dumps({'selection': selection, 'recorded': sum(c['origin']=='recorded' for c in cases),
                      'synthetic': sum(c['origin']=='synthetic_control' for c in cases), 'total': len(cases)}, ensure_ascii=False))


if __name__ == '__main__':
    main()
