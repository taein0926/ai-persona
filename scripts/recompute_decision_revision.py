"""판단 수정 후 동일 초기 조건을 별도 실행에 계산하고 비교한다. 활성 결과는 보존한다."""
import argparse
from collections import Counter
from contextlib import redirect_stdout, redirect_stderr
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import time
import traceback


def sha(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def save(path, value, indent=2):
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=indent), encoding='utf-8')
    temporary.replace(path)


def stamp():
    return datetime.now(timezone.utc).isoformat()


class ProgressLog:
    def __init__(self, stream, log, run, state):
        self.stream, self.log, self.run, self.state = stream, log, run, state
        self.buffer = ''

    def write(self, text):
        self.stream.write(text)
        self.log.write(text)
        self.log.flush()
        self.buffer += text
        while '\n' in self.buffer:
            line, self.buffer = self.buffer.split('\n', 1)
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if isinstance(record, dict) and 'time_s' in record:
                self.state.update(simulation_time_s=record['time_s'], updated_at=stamp())
                if 'private_phases' in record:
                    self.state['phases'] = record['private_phases']
                save(self.run / 'progress.json', self.state)
        return len(text)

    def flush(self):
        self.stream.flush()
        self.log.flush()


def execute(root, baseline, run, state, reuse_cache_from=None):
    output = root / 'output'
    workspace = run / 'workspace'
    inputs = run / 'inputs'
    inputs.mkdir()
    old_manifest = json.loads((baseline / 'manifest.json').read_bytes())
    old_report = json.loads((baseline / 'report.json').read_bytes())
    assert sha(baseline / 'results.json') == old_report['result_sha256']
    preserved_paths = [baseline / 'results.json', output / 'gaehwasan/results.json',
                       output / 'gaehwasan/private_verification/activation.json',
                       output / 'gaehwasan/display_selection.json', output / 'latest/results.json']
    preserved_paths += list((output / 'simulation_runs').glob('*/results.json'))
    preserved = {str(p): sha(p) for p in preserved_paths if p.is_file()}
    for name in ('src', 'configs', 'scripts'):
        shutil.copytree(root / name, workspace / name, ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    shutil.copytree(root / 'data/processed', workspace / 'data/processed')
    shutil.copytree(root / 'data/raw', workspace / 'data/raw')
    shutil.copy2(__file__, run / 'run.py')
    for name in ('persona_source.json', 'profiles.json'):
        shutil.copy2(baseline / 'inputs' / name, inputs / name)
    shutil.copy2(output / 'ollama/runtime_config.json', inputs / 'runtime_config.json')
    assert sha(inputs / 'runtime_config.json') == sha(baseline / 'inputs/runtime_config.json')
    source = output / 'gaehwasan/persona_source.json'
    prepared = output / 'gaehwasan/profile_preparations/full_persona/full_persona_traits_v3/profiles.json'
    assert sha(source) == sha(inputs / 'persona_source.json') == old_manifest['source_sha256']
    assert sha(prepared) == sha(inputs / 'profiles.json') == old_manifest['profiles_sha256']
    config = workspace / 'configs/scenarios/gaehwasan.json'
    assert sha(config) == sha(baseline / 'workspace/configs/scenarios/gaehwasan.json')
    fds = output / 'fds/gaehwasan/derived'
    for name, digest in old_manifest['fds_files'].items():
        assert sha(fds / name) == digest
    changed = [name for name, digest in old_manifest['input_files'].items()
               if sha(workspace / name) != digest]
    allowed = {'src/persona_evac/llm/private_decisions.py',
               'src/persona_evac/integration/private_strategy.py',
               'src/persona_evac/integration/private_agents.py',
               'src/persona_evac/integration/personal_space.py',
               'src/persona_evac/integration/station_connectors.py',
               'src/persona_evac/integration/connector_stalls.py',
               'src/persona_evac/integration/station_dynamics.py'}
    assert set(changed) <= allowed, f'검토한 범위 이외의 계산 코드가 달라졌습니다: {changed}'
    os.environ['PERSONA_EVAC_OUTPUT'] = str(output)
    reused_cache={}
    if reuse_cache_from is not None:
        prior_manifest=json.loads((reuse_cache_from/'manifest.json').read_bytes())
        assert prior_manifest['model_digest']==old_manifest['model_digest']
        assert sha(reuse_cache_from/'inputs/runtime_config.json')==sha(inputs/'runtime_config.json')
        cache_source=reuse_cache_from/'decision_cache'
        reused_cache={str(p.relative_to(cache_source)):sha(p) for p in cache_source.rglob('*.json')}
        shutil.copytree(cache_source,run/'decision_cache')
        assert all(sha(run/'decision_cache'/p)==digest for p,digest in reused_cache.items())
        save(run/'reused_cache_manifest.json',{'source_run':str(reuse_cache_from),'files':reused_cache,
             'rule':'입력·프롬프트·스키마·정책·모델·추론 설정이 모두 일치하는 해시 키만 재사용'})
    os.environ['PERSONA_EVAC_DECISION_CACHE'] = str(run / 'decision_cache')
    sys.path.insert(0, str(workspace / 'src'))
    os.chdir(workspace)
    from persona_evac.integration.station import run_station
    from persona_evac.llm.ollama import LocalOllama
    from persona_evac.llm.private_decisions import DECISION_REVISION, validate_private
    from persona_evac.persona.experimental_profile import ExperimentalProfiles
    from persona_evac.station_artifacts import station_signature
    local = LocalOllama()
    assert local.model == old_manifest['model'] and local.digest == old_manifest['model_digest']
    settings = old_manifest['settings']
    agents = json.loads((inputs / 'persona_source.json').read_bytes())['variants']['C']
    profiles = ExperimentalProfiles(output / 'gaehwasan/private_profile_cache', local,
                                   seed=settings['experiment_seed'], method=settings['profile_method'])
    cached = profiles.prepare(agents, cache_only=True)
    saved = {r['agent_id']: r['profile'] for r in json.loads((inputs / 'profiles.json').read_bytes())['profiles']}
    assert cached == saved and not local.calls
    input_files = {str(p.relative_to(workspace)): sha(p)
                   for folder in ('src', 'configs') for p in (workspace / folder).rglob('*') if p.is_file()}
    manifest = {'started_at': state['started_at'], 'baseline': str(baseline),
                'baseline_sha256': old_report['result_sha256'], 'decision_revision': DECISION_REVISION,
                'changed_compute_files': changed, 'input_files': input_files,
                'source_sha256': sha(inputs / 'persona_source.json'), 'profiles_sha256': sha(prepared),
                'settings': settings, 'model': local.model, 'model_digest': local.digest,
                'model_settings': local.settings, 'fds_files': old_manifest['fds_files'],
                'implementation_sha256': station_signature(), 'preserved_files': preserved,
                'decision_cache': ('이번 실행 전용 빈 캐시' if not reused_cache else
                    f'기존 실행의 판단 캐시 파일 {len(reused_cache)}개 복사·동일 입력 해시만 재사용'),
                'reused_cache_source':str(reuse_cache_from) if reuse_cache_from else None,
                'activation_policy': '별도 결과 저장·기존 활성 결과 보존',
                'comparison_scope': ('동일 초기 조건·판단 정책에서 개찰구 통행 우선순위·진척 기억, 성긴·세밀 관측 경계 분리·실제 도달 횟수에 따른 지역 방문 기억·보행 시간 기반 탐색 후보 비교 수정 후 재계산'
                    if old_manifest.get('decision_revision') == DECISION_REVISION else
                    '판단 프롬프트·경험 허용 조건 수정, 기존 의도적 추월 제거, 시설 입구 합류·진입 간격 수정이 함께 반영됨')}
    save(run / 'manifest.json', manifest)
    state.update(status='계산 중', simulation_time_s=0, decision_revision=DECISION_REVISION)
    save(run / 'progress.json', state)
    result_path = run / 'results.json'
    started = time.perf_counter()
    run_station(inputs / 'persona_source.json', config, result_path, gemma=True, **settings)
    state.update(status='결과 검증 중')
    save(run / 'progress.json', state)
    result = json.loads(result_path.read_bytes())
    result['computation'].update(kind='recomputed_with_revised_decisions_and_portal_recovery',
                                 decision_revision=DECISION_REVISION,
                                 portal_approach_recovery=result['scenario']['movement']['portal_approach_recovery'])
    save(result_path, result, indent=None)
    before = json.loads((baseline / 'results.json').read_bytes())
    old_agents = {a['agent_id']: a for a in before['agents']}
    keys = ('persona', 'mapping', 'spawn', 'pre_movement_s', 'desired_speed_mps', 'experimental_profile')
    assert all(all(a.get(k) == old_agents[a['agent_id']].get(k) for k in keys) for a in result['agents'])
    assert result['performance']['profile_inference_calls'] == 0
    fallback = [d for d in result['decisions'] if d['source'] == 'fallback']
    for d in result['decisions']:
        if d['source'] == 'fallback':
            continue
        assert d['decision_revision'] == DECISION_REVISION
        validated = validate_private({str(d['agent_id']): d.get('raw_model_choice', d['model_choice'])}, [d['observation']])[0]
        assert validated['priority'] == d['priority']
        if d.get('execution_source') != 'stair_physical_constraint':
            assert validated['final_target'] == d['final_target']
    assert all(sha(Path(p)) == digest for p, digest in preserved.items())
    assert all(sha(fds / name) == digest for name, digest in manifest['fds_files'].items())
    # 같은 사람의 실제 궤적·최종 결과 변화. 경로 분기 후 관측은 같지 않으므로 성향의 인과 효과로 해석하지 않는다.
    differences = [{'agent_id': a['agent_id'], 'before_exit': old_agents[a['agent_id']].get('exit_id'),
                    'after_exit': a.get('exit_id'), 'before_evacuation_s': old_agents[a['agent_id']]['evacuation_time_s'],
                    'after_evacuation_s': a['evacuation_time_s'],
                    'trajectory_changed': a['segments'] != old_agents[a['agent_id']]['segments']}
                   for a in result['agents']]
    comparison = {'before_summary': before['summary'], 'after_summary': result['summary'],
                  'before_strategies': dict(Counter(d['priority'] for d in before['decisions'])),
                  'after_strategies': dict(Counter(d['priority'] for d in result['decisions'])),
                  'agents': differences, 'initial_conditions_identical': True,
                  'comparison_scope': manifest['comparison_scope'],
                  'interpretation_limit': '동일 초기 조건의 한 쌍 비교이며 판단 수정만의 효과나 성향별 인과 효과·통계적 유의성을 뜻하지 않습니다.'}
    save(run / 'comparison.json', comparison)
    from persona_evac.integration.connector_stalls import audit_connector_approaches
    from persona_evac.integration.station_connectors import compile_network
    movement_validation = audit_connector_approaches(result, compile_network(json.loads(config.read_bytes())))
    save(run / 'connector_approach_audit.json', movement_validation)
    report = {'status': '계산 완료·미적용', 'finished_at': stamp(), 'wall_s': time.perf_counter() - started,
              'result_sha256': sha(result_path), 'summary': result['summary'], 'termination': result['termination'],
              'performance': result['performance'], 'decision_revision': DECISION_REVISION,
              'decision_sources': dict(Counter(d['source'] for d in result['decisions'])),
              'fallback_count': len(fallback), 'fallback_errors': dict(Counter(d.get('error', '') for d in fallback)),
              'initial_conditions_identical': True, 'existing_results_preserved': True,
              'connector_approach_validation_passed': movement_validation['passed']}
    if not movement_validation['passed']:
        report['status'] = '계산 완료·장기 정체 검토 필요·미적용'
    save(run / 'report.json', report)
    state.update(status=report['status'], finished_at=report['finished_at'], updated_at=report['finished_at'],
                 simulation_time_s=result['summary']['total_time_s'], summary=result['summary'])
    save(run / 'progress.json', state)
    print(json.dumps(report, ensure_ascii=False), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--baseline', type=Path, required=True)
    parser.add_argument('--output-dir', type=Path, required=True)
    parser.add_argument('--reuse-cache-from', type=Path)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    baseline, run = args.baseline.resolve(), args.output_dir.resolve()
    if not run.is_relative_to(root / 'output/simulation_runs'):
        raise ValueError('새 실행은 output/simulation_runs 안에 저장해야 합니다.')
    run.mkdir(parents=True, exist_ok=False)
    state = {'status': '사전 검증 중', 'started_at': stamp()}
    with (run / 'run.log').open('w', encoding='utf-8') as log:
        stream = ProgressLog(sys.stdout, log, run, state)
        with redirect_stdout(stream), redirect_stderr(stream):
            try:
                execute(root, baseline, run, state,args.reuse_cache_from.resolve() if args.reuse_cache_from else None)
            except BaseException as exc:
                state.update(status='실패', error=str(exc), finished_at=stamp())
                save(run / 'progress.json', state)
                traceback.print_exc()
                raise


if __name__ == '__main__':
    main()

