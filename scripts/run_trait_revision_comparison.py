"""확정된 실제·합성 장면에서 수정 전후 정책을 동일 조건으로 실제 추론한다."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from copy import deepcopy
import csv
from datetime import datetime, timezone
import hashlib
from html import escape
import importlib.util
import json
from pathlib import Path
import time

from persona_evac.llm import private_decisions as after
from persona_evac.llm.ollama import LocalOllama, atomic_json
from persona_evac.integration.private_strategy import resolve_private, eligible_experience_ids
from compare_decision_traits import digest, file_hash, intervene, choice_signature

ROOT = Path('output/analysis/trait_revision/20261104')
RUN = ROOT / 'comparison'
LEVELS = ('low', 'normal', 'high')
LABELS = {'risk_avoidance': '위험 회피', 'crowd_avoidance': '혼잡 회피', 'waiting_patience': '대기 인내',
          'exploration': '탐색 적극성', 'social_following': '타인 추종성'}
STRATEGIES = {'experience': '막힌 경험', 'environment': '현재 관측', 'time': '이동 부담', 'risk': '위험',
              'crowding': '혼잡', 'patience': '대기', 'follow': '타인 추종', 'explore': '탐색'}
ORIGINS = {'recorded': '기존 실행 장면', 'synthetic_control': '합성 통제 장면'}


def load_before():
    spec = importlib.util.spec_from_file_location('trait_revision_before', ROOT / 'private_decisions_before.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def trial(task, case, module, expected_digest):
    path = RUN / 'trials' / f"{task['id']}.json"
    if path.exists():
        saved = json.loads(path.read_text(encoding='utf-8'))
        if saved['task'] != task:
            raise ValueError('저장된 비교 조건이 다릅니다.')
        return saved
    o = intervene(case['observation'], case['trait'], task['level'])
    body, schema = [module.project_private(o)], module.private_schema([o])
    result = {'task': task, 'status': 'failed', 'input_sha256': digest(body), 'observation_sha256': digest(o),
              'schema': schema, 'eligible_experience_ids': sorted(eligible_experience_ids(o)), 'attempts': []}
    local = LocalOllama()
    local.settings['num_ctx'] = 4096
    if local.digest != expected_digest:
        raise ValueError('비교 중 모델 가중치가 변경되었습니다.')
    try:
        for attempt in range(2):
            record = {'attempt': attempt + 1}
            try:
                raw, metrics = local.generate(module.PROMPT, body, schema, 768)
                record.update(raw_response=raw, metrics=metrics)
                choice = module.validate_private(raw, [o])[0]
                record['status'] = 'success'
                result.update(status='success', choice=choice)
            except Exception as exc:
                record.update(status='failed', error=f'{type(exc).__name__}: {exc}')
            result['attempts'].append(record)
            if result['status'] == 'success':
                break
    finally:
        local.client.close()
    atomic_json(path, result)
    return result


def summarize(cases, trials):
    lookup = {(r['task']['case_id'], r['task']['policy'], r['task']['repeat'], r['task']['level']): r for r in trials}
    results = []
    for case in cases:
        result = {k: v for k, v in case.items() if k not in {'observation', 'original_saved_choice'}}
        result['agent_id'] = case['observation']['agent_id']
        result['time_s'] = case['observation']['time_s']
        result['policies'] = {}
        for policy in ('before', 'after'):
            rounds = []
            for repeat in (1, 2):
                rows = [lookup[(case['case_id'], policy, repeat, level)] for level in LEVELS]
                if any(r['status'] != 'success' for r in rows):
                    rounds.append({'repeat': repeat, 'category': 'incomplete', 'levels': {}})
                    continue
                normal_choice = rows[1]['choice']['model_choice']
                values = {}
                for level, row in zip(LEVELS, rows):
                    choice = row['choice']
                    o = intervene(case['observation'], case['trait'], level)
                    normal_o = intervene(case['observation'], case['trait'], 'normal')
                    values[level] = {'priority': choice['priority'], 'movement': choice['requested_movement'],
                        'target': choice['final_target'], 'model_choice': choice_signature(choice['model_choice']),
                        'fixed_normal_cost_target': resolve_private(normal_o, choice['model_choice'])[0],
                        'fixed_normal_choice_target': resolve_private(o, normal_choice)[0]}
                strategy = len({v['priority'] for v in values.values()}) > 1
                target = len({v['target'] for v in values.values()}) > 1
                rounds.append({'repeat': repeat, 'levels': values, 'strategy_changed': strategy, 'target_changed': target,
                    'movement_changed': len({v['movement'] for v in values.values()}) > 1,
                    'category': 'both' if strategy and target else 'strategy_only' if strategy else 'target_only' if target else 'same',
                    'model_choice_effect_at_normal_cost': len({v['fixed_normal_cost_target'] for v in values.values()}) > 1,
                    'cost_effect_at_normal_choice': len({v['fixed_normal_choice_target'] for v in values.values()}) > 1})
            complete = all(r['category'] != 'incomplete' for r in rounds)
            signatures = [digest({l: {k: v[k] for k in ('priority', 'movement', 'target')} for l, v in r['levels'].items()}) for r in rounds]
            result['policies'][policy] = {'rounds': rounds, 'complete': complete,
                'repeatable': complete and len(set(signatures)) == 1,
                'category': rounds[0]['category'] if len({r['category'] for r in rounds}) == 1 else 'variable'}
        results.append(result)
    groups = []
    for origin in ORIGINS:
        for trait in LABELS:
            selected = [c for c in results if c['origin'] == origin and c['trait'] == trait]
            group = {'origin': origin, 'trait': trait, 'count': len(selected)}
            for policy in ('before', 'after'):
                group[policy] = {'categories': dict(Counter(c['policies'][policy]['category'] for c in selected)),
                    'repeatable': sum(c['policies'][policy]['repeatable'] for c in selected)}
            groups.append(group)
    return {'cases': results, 'groups': groups, 'successful_trials': sum(r['status'] == 'success' for r in trials),
        'failed_trials': sum(r['status'] != 'success' for r in trials), 'actual_requests': sum(len(r['attempts']) for r in trials),
        'strategy_counts': {policy: dict(Counter(r['choice']['priority'] for r in trials if r['status'] == 'success' and r['task']['policy'] == policy)) for policy in ('before', 'after')},
        'limitations': ['기존 실행에서 추린 장면과 합성 통제 장면은 분리 집계한다. 선택 갈등을 강화한 진단 표본이므로 전체 대피의 변화율을 추정하지 않는다.',
            '목표는 경로 선택 코드의 출력이다. 실제 이동 궤적·대피 시간·안전 결과는 재실행하지 않았다.',
            '온도 0·고정 시드의 두 반복은 실행 일관성 검사이며 통계적 유의성 검정이 아니다.',
            '전략·목표 동일 범주에서도 이동 의도나 참조 근거가 다를 수 있다. 세부 결과는 각 등급에 별도 기록한다.',
            '비용 보통 고정·선택 보통 고정 계산은 분리 진단이며 두 효과를 더할 수 없다.']}


def write_report(report):
    atomic_json(RUN / 'report.json', report)
    with (RUN / 'comparison.csv').open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.writer(stream)
        writer.writerow(['장면', '출처', '성향', '정책', '반복', '등급', '전략', '이동 의도', '계산 목표', '비용 보통 고정 목표', '선택 보통 고정 목표'])
        for c in report['cases']:
            for policy, p in c['policies'].items():
                for r in p['rounds']:
                    for level, v in r['levels'].items():
                        writer.writerow([c['case_id'], ORIGINS[c['origin']], LABELS[c['trait']], policy, r['repeat'], level,
                            v['priority'], v['movement'], v['target'], v['fixed_normal_cost_target'], v['fixed_normal_choice_target']])
    def table(headers, rows):
        return '<table><thead><tr>'+''.join('<th>'+escape(str(v))+'</th>' for v in headers)+'</tr></thead><tbody>'+''.join(
            '<tr>'+''.join('<td>'+escape(str(v))+'</td>' for v in row)+'</tr>' for row in rows)+'</tbody></table>'
    html = ['<!doctype html><html lang="ko"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>성향 판단 수정 전후 비교</title>',
        '<style>body{font:15px/1.65 system-ui,sans-serif;background:#f2f5f8;color:#182633;margin:0}main{max-width:1200px;margin:auto;padding:30px}h1{font-size:28px}table{width:100%;border-collapse:collapse;background:white;margin:12px 0}th,td{text-align:left;padding:9px;border-bottom:1px solid #dce3e9}th{background:#e7edf4}details{background:white;padding:14px 18px;margin:12px 0;border-radius:10px}summary{cursor:pointer;font-weight:600}.note{padding:16px;background:#e4eef7;border-radius:10px}.scroll{overflow-x:auto}select{font:inherit;padding:6px;margin:6px}small{color:#566474}</style><main>',
        '<h1>성향 판단 수정 전후 비교</h1><p>같은 관측·기억·선택지에서 성향 하나만 낮음·보통·높음으로 바꾸고, 수정 전후 정책으로 각각 두 번 새로 추론했습니다.</p>',
        f"<p class='note'>성공 판단 {report['successful_trials']}회 · 실패 {report['failed_trials']}회. <strong>이동 목표는 계산 결과이며 실제 궤적은 재실행하지 않았습니다.</strong> 합성 장면은 실제 기록과 분리해 읽어야 합니다.</p>"]
    for origin, label in ORIGINS.items():
        html.append('<h2>'+label+'</h2><div class="scroll">')
        rows = []
        for g in report['groups']:
            if g['origin'] != origin:
                continue
            for policy in ('before', 'after'):
                cats = g[policy]['categories']
                rows.append([LABELS[g['trait']], '수정 전' if policy == 'before' else '수정 후', g['count'],
                             *[cats.get(k, 0) for k in ('strategy_only', 'target_only', 'both', 'same', 'variable')], g[policy]['repeatable']])
        html.append(table(['성향', '정책', '장면 수', '전략만 변화', '목표만 변화', '둘 다 변화', '전략·목표 동일', '분류 변동', '반복 일치'], rows)+'</div>')
    html.append('<h2>장면별 상세</h2><label>출처<select id="origin"><option value="">전체</option>'+''.join(f'<option value="{k}">{v}</option>' for k,v in ORIGINS.items())+'</select></label>')
    html.append('<label>성향<select id="trait"><option value="">전체</option>'+''.join(f'<option value="{k}">{v}</option>' for k,v in LABELS.items())+'</select></label><p id="count"></p>')
    category_labels = {'strategy_only': '전략만 변화', 'target_only': '목표만 변화', 'both': '전략·목표 모두 변화', 'same': '전략·목표 동일', 'variable': '반복 분류 변동', 'incomplete': '미완료'}
    for c in report['cases']:
        html.append(f'<details data-origin="{c["origin"]}" data-trait="{c["trait"]}"><summary>'+escape(f"{c['case_id']} · {ORIGINS[c['origin']]} · {LABELS[c['trait']]} · 수정 후 {category_labels[c['policies']['after']['category']]}")+'</summary>')
        html.append('<p>'+escape(c['description'])+'</p><small>'+escape(f"인물 {c['agent_id']} · {c['time_s']}초 · 반복 일치: 수정 전 {c['policies']['before']['repeatable']}, 수정 후 {c['policies']['after']['repeatable']}")+'</small>')
        if c.get('parameters'):
            html.append('<p>합성 조건: '+escape(json.dumps(c['parameters'], ensure_ascii=False))+'</p>')
        rows = []
        for policy, p in c['policies'].items():
            for r in p['rounds']:
                for key, label in (('priority','LLM 전략'), ('movement','이동 의도'), ('target','계산 목표'), ('fixed_normal_cost_target','비용 보통 고정 목표'), ('fixed_normal_choice_target','선택 보통 고정 목표')):
                    values = [r['levels'].get(level, {}).get(key, '미완료') for level in LEVELS]
                    if key == 'priority':
                        values = [STRATEGIES.get(v, v) for v in values]
                    rows.append(['수정 전' if policy == 'before' else '수정 후', r['repeat'], label, *values])
        html.append('<div class="scroll">'+table(['정책', '반복', '항목', '낮음', '보통', '높음'], rows)+'</div></details>')
    html.append('<p><a href="report.json">원본 집계 JSON</a> · <a href="comparison.csv">등급별 CSV</a> · <a href="manifest.json">실행 서명</a></p></main><script>function filter(){let n=0;document.querySelectorAll("details").forEach(d=>{d.hidden=(originSelect.value&&d.dataset.origin!==originSelect.value)||(traitSelect.value&&d.dataset.trait!==traitSelect.value);if(!d.hidden)n++});document.getElementById("count").textContent=n+"개 장면 표시"}const originSelect=document.getElementById("origin"),traitSelect=document.getElementById("trait");originSelect.onchange=traitSelect.onchange=filter;filter();</script></html>')
    (RUN / 'comparison.html').write_text(''.join(html), encoding='utf-8')


def main():
    data = json.loads((ROOT / 'cases.json').read_text(encoding='utf-8'))
    before = load_before()
    local = LocalOllama()
    local.settings['num_ctx'] = 4096
    signatures = {'cases_sha256': file_hash(ROOT / 'cases.json'), 'settings': local.settings,
                  'code': {str(p): file_hash(p) for p in (Path(__file__), ROOT/'private_decisions_before.py',
                    Path(after.__file__), Path(resolve_private.__code__.co_filename))}}
    local.client.close()
    if RUN.exists():
        if json.loads((RUN/'manifest.json').read_text(encoding='utf-8'))['signatures'] != signatures:
            raise ValueError('입력·코드·모델 설정이 달라 기존 실행을 재개할 수 없습니다.')
    else:
        RUN.mkdir()
        atomic_json(RUN/'manifest.json', {'signatures': signatures, 'created_at_utc': datetime.now(timezone.utc).isoformat(),
            'decision_revision': after.DECISION_REVISION, 'source': data['source'], 'rounds': 2, 'workers': 2})
    tasks = []
    for i, case in enumerate(data['cases']):
        if digest(case['observation']) != case['observation_sha256']:
            raise ValueError('확정한 관측이 변경되었습니다.')
        assert before.project_private(case['observation']) == after.project_private(case['observation'])
        for repeat in (1, 2):
            policies = ('before','after') if (i+repeat)%2 else ('after','before')
            offset = (i+repeat)%3
            for level in LEVELS[offset:]+LEVELS[:offset]:
                for policy in policies:
                    tasks.append(({'id': f"{case['case_id']}__{policy}__r{repeat}__{level}", 'case_id':case['case_id'],
                                   'policy':policy,'repeat':repeat,'level':level}, case, before if policy=='before' else after))
    started = time.perf_counter()
    trials = []
    print(f"수정 전후 비교 시작: {len(data['cases'])}개 장면 · {len(tasks)}회", flush=True)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(trial, task, case, module, local.digest) for task, case, module in tasks]
        for f in as_completed(futures):
            trials.append(f.result())
            if len(trials)%10 == 0 or len(trials)==len(tasks):
                progress = {'completed':len(trials),'total':len(tasks),'failed':sum(t['status']!='success' for t in trials),
                            'elapsed_s':round(time.perf_counter()-started,1)}
                atomic_json(RUN/'progress.json', progress)
                print(f"진행 {progress['completed']}/{progress['total']} · 실패 {progress['failed']} · {progress['elapsed_s']}초",flush=True)
    report = summarize(data['cases'], trials)
    report.update(signatures=signatures, wall_s=round(time.perf_counter()-started,2))
    write_report(report)
    print(json.dumps({'successful_trials':report['successful_trials'],'failed_trials':report['failed_trials'],'strategy_counts':report['strategy_counts'],'groups':report['groups']},ensure_ascii=False),flush=True)
    if report['failed_trials']:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
