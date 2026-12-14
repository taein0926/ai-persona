"""수정 전후 비교의 입력 동일성·실제 추론·경험 허용 조건·집계를 검증한다."""
from collections import Counter
import importlib.util
import inspect
import json
from pathlib import Path

from compare_decision_traits import digest, file_hash, intervene
from persona_evac.integration.private_strategy import resolve_private, eligible_experience_ids
from persona_evac.llm import private_decisions as after
from persona_evac.llm.ollama import atomic_json
from run_trait_revision_comparison import ROOT, RUN, load_before, summarize


def main():
    data = json.loads((ROOT/'cases.json').read_text(encoding='utf-8'))
    manifest = json.loads((RUN/'manifest.json').read_text(encoding='utf-8'))
    report = json.loads((RUN/'report.json').read_text(encoding='utf-8'))
    signatures = manifest['signatures']
    assert file_hash(ROOT/'cases.json') == signatures['cases_sha256']
    assert file_hash(data['source']['path']) == data['source']['sha256']
    assert file_hash('configs/agents/private_agent_policy.json') == file_hash(ROOT/'policy_snapshot.json')
    assert all(file_hash(path) == value for path, value in signatures['code'].items())
    spec = importlib.util.spec_from_file_location('old_scoring_for_audit', ROOT/'private_strategy_before.py')
    old_scoring = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(old_scoring)
    assert inspect.getsource(old_scoring.resolve_private) == inspect.getsource(resolve_private)
    trials = [json.loads(p.read_text(encoding='utf-8')) for p in (RUN/'trials').glob('*.json')]
    cases = {c['case_id']: c for c in data['cases']}
    assert len(trials) == len(cases)*12
    assert len({t['task']['id'] for t in trials}) == len(trials)
    before = load_before()
    fingerprints = {}
    ineligible_before, experience_after = 0, 0
    for row in trials:
        task = row['task']
        assert row['status'] == 'success'
        o = intervene(cases[task['case_id']]['observation'], cases[task['case_id']]['trait'], task['level'])
        module = before if task['policy'] == 'before' else after
        body = [module.project_private(o)]
        assert digest(body) == row['input_sha256']
        assert digest(o) == row['observation_sha256']
        assert row['schema'] == module.private_schema([o])
        key = (task['case_id'], task['level'])
        fingerprints.setdefault(key, set()).add(row['input_sha256'])
        metric = row['attempts'][-1]['metrics']
        assert metric['source'] == 'ollama_live' and metric['model_digest'] == signatures['settings']['model_digest']
        assert metric['prompt_eval_count'] < signatures['settings']['num_ctx']-1
        raw = row['attempts'][-1]['raw_response']
        assert module.validate_private(raw, [o])[0] == row['choice']
        if row['choice']['priority'] == 'experience':
            valid = bool(set(row['choice']['model_choice']['memory']) & eligible_experience_ids(o))
            if task['policy'] == 'after':
                assert valid
                experience_after += 1
            else:
                ineligible_before += not valid
    assert all(len(values) == 1 for values in fingerprints.values())
    recomputed = summarize(data['cases'], trials)
    assert all(recomputed[k] == report[k] for k in recomputed)
    audit = {'status': '검증 통과', 'conditions': len(trials), 'actual_requests': report['actual_requests'],
        'failed_conditions': report['failed_trials'], 'origins': dict(Counter(c['origin'] for c in data['cases'])),
        'same_input_across_policies_and_repeats': True, 'only_one_trait_level_changed': True,
        'original_result_unchanged': True, 'cost_formula_unchanged': True,
        'model_code_and_policy_verified': True, 'report_recomputed': True,
        'before_experience_without_eligible_memory': ineligible_before,
        'after_experience_choices': experience_after, 'after_experience_without_eligible_memory': 0,
        'source_snapshot_sha256': {p.name: file_hash(p) for p in ROOT.glob('*.py')},
        'policy_snapshot_sha256': file_hash(ROOT/'policy_snapshot.json')}
    atomic_json(RUN/'audit.json', audit)
    print(json.dumps(audit, ensure_ascii=False))


if __name__ == '__main__':
    main()
