"""검증된 계단 앞 화재 자료로 100명 또는 200명·500초를 별도 폴더에 계산한다."""
import argparse
from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sys
import time
import traceback


def stamp():
    return datetime.now(timezone.utc).isoformat()


def sha(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def save(path, value, indent=2):
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=indent), encoding='utf-8')
    temporary.replace(path)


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


def execute(root, run, fds, state, agent_count):
    output = root / 'output'
    workspace, inputs, runtime = run / 'workspace', run / 'inputs', run / 'runtime_output'
    inputs.mkdir()
    preserved_paths = [output / 'gaehwasan/results.json', output / 'latest/results.json',
                       output / 'gaehwasan/private_verification/activation.json',
                       output / 'gaehwasan/display_selection.json']
    preserved_paths += list((output / 'simulation_runs').glob('*/results.json'))
    preserved = {str(p): sha(p) for p in preserved_paths if p.is_file()}
    for name in ('src', 'configs', 'scripts'):
        shutil.copytree(root / name, workspace / name,
                        ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    shutil.copy2(__file__, run / 'run.py')
    shutil.copytree(output / 'gaehwasan/private_profile_cache', runtime / 'gaehwasan/private_profile_cache')
    (runtime / 'ollama').mkdir(parents=True)
    shutil.copy2(output / 'ollama/runtime_config.json', runtime / 'ollama/runtime_config.json')
    shutil.copy2(output / 'ollama/runtime_config.json', inputs / 'runtime_config.json')
    os.environ['PERSONA_EVAC_OUTPUT'] = str(runtime)
    os.environ['PERSONA_EVAC_DECISION_CACHE'] = str(run / 'decision_cache')
    sys.path.insert(0, str(workspace / 'src'))
    os.chdir(workspace)

    from persona_evac.agent_policy import POLICY
    from persona_evac.integration.fds_environment import FireField, geometry_hash
    from persona_evac.integration.station import StationRequest, initialize_station
    from persona_evac.integration.station_dynamics import simulate
    from persona_evac.llm.baseline_profile import POLICY as BASELINE_POLICY
    from persona_evac.llm.ollama import LocalOllama
    from persona_evac.llm.private_decisions import DECISION_REVISION, validate_private
    from persona_evac.persona.experimental_profile import ExperimentalProfiles
    from persona_evac.persona.full_profile import CONFIG as PROFILE_CONFIG
    from persona_evac.persona.population_inputs import population_input_paths
    from persona_evac.station_artifacts import station_signature

    source_path, population_config_path = population_input_paths(output / 'gaehwasan/persona_source.json',
                                            root / 'configs/scenarios/gaehwasan.json', agent_count)
    profiles_path = source_path.parent / 'profile_preparations/full_persona' / PROFILE_CONFIG['version'] / 'profiles.json'
    for source, target in ((source_path, 'persona_source.json'), (profiles_path, 'profiles.json'),
                           (fds / 'scenario.json', 'fds_scenario.json'),
                           (population_config_path, 'population_scenario.json'),
                           (fds / 'gaehwasan.fds', 'gaehwasan.fds'),
                           (fds / 'validation.json', 'fds_validation.json')):
        shutil.copy2(source, inputs / target)
    source = json.loads((inputs / 'persona_source.json').read_bytes())
    fds_config = json.loads((inputs / 'fds_scenario.json').read_bytes())
    population_config = json.loads((inputs / 'population_scenario.json').read_bytes())
    # 인원 준비 자료의 시작 위치만 적용한다. FDS 원본 및 화재·공간 설정은 그대로 보존한다.
    population_fire_config = deepcopy(population_config)
    population_fire_config['fire'] = deepcopy(fds_config['fire'])
    assert geometry_hash(population_fire_config) == geometry_hash(fds_config)
    assert len(population_config['spawn_points']) >= agent_count
    config = deepcopy(fds_config)
    config['spawn_points'] = deepcopy(population_config['spawn_points'])
    assert geometry_hash(config) == geometry_hash(fds_config)
    save(inputs / 'scenario.json', config)
    validation = json.loads((inputs / 'fds_validation.json').read_bytes())
    assert config['id'] == 'gaehwasan_stair_fire' and config.get('simulation_enabled') is True
    assert validation['status'] == 'validated' and validation['time_end_s'] == 500
    fds_names = ('scenario.json', 'gaehwasan.fds', 'gaehwasan.out', 'validation.json',
                 'derived/metadata.json', 'derived/fields.npz')
    fds_files = {name: sha(fds / name) for name in fds_names}
    assert validation['deck_sha256'] == fds_files['gaehwasan.fds']
    assert validation['fields_sha256'] == fds_files['derived/fields.npz']
    assert 'FDS completed successfully' in (fds / 'gaehwasan.out').read_text(errors='replace')
    field = FireField(config, fds / 'derived', fds / 'gaehwasan.fds')
    field.require_gases()
    assert field.offset == 0 and float(field.times[-1]) == 500
    closures = config['fire']['stair_closures']
    assert any(c['stair_id'] == 'A_E' and c['start_s'] == 50 for c in closures)

    request = StationRequest(behavior_mode='gemma', fire_mode='fds', agent_count=agent_count,
                             duration_s=500, profile_method='full_persona',
                             experiment_seed=POLICY['experiment_seed'])
    local = LocalOllama()
    originals = sorted(source['variants']['C'], key=lambda a: a['agent_slot'])[:request.agent_count]
    assert len(originals) == request.agent_count
    for person in originals:
        mapping = person['provenance']['mapping']
        assert not person.get('classification_pending') and mapping['policy'] == BASELINE_POLICY
        assert mapping.get('source_ref', source['provenance']['model']) == local.model
        assert mapping.get('model_digest', source['provenance']['mapping_settings']['model_digest']) == local.digest
    initial = initialize_station(source, config, request)['agents']
    profiles = ExperimentalProfiles(runtime / 'gaehwasan/private_profile_cache', local,
                                    seed=request.experiment_seed, method='full_persona')
    cached = profiles.prepare(initial, cache_only=True)
    prepared = json.loads((inputs / 'profiles.json').read_bytes())
    assert prepared['source_sha256'] == sha(inputs / 'persona_source.json')
    saved = {row['agent_id']: row['profile'] for row in prepared['profiles']}
    assert all(cached[a['agent_id']] == saved[a['source_agent_id']] for a in initial)
    assert not local.calls
    input_files = {p.relative_to(workspace).as_posix(): sha(p)
                   for folder in ('src', 'configs', 'scripts')
                   for p in (workspace / folder).rglob('*') if p.is_file() and p.suffix != '.pyc'}
    signature = station_signature()
    manifest = {'started_at': state['started_at'], 'settings': request.model_dump(),
                'source_path': str(source_path), 'source_sha256': sha(inputs / 'persona_source.json'),
                'population_config_path': str(population_config_path),
                'population_config_sha256': sha(inputs / 'population_scenario.json'),
                'fds_scenario_sha256': sha(inputs / 'fds_scenario.json'),
                'profiles_sha256': sha(inputs / 'profiles.json'),
                'config_sha256': sha(inputs / 'scenario.json'), 'input_files': input_files,
                'fds_directory': str(fds), 'fds_files': fds_files,
                'model': local.model, 'model_digest': local.digest, 'model_settings': local.settings,
                'implementation_sha256': signature, 'decision_revision': DECISION_REVISION,
                'preserved_files': preserved,
                'decision_cache': '이번 실행 전용 빈 캐시',
                'activation_policy': '별도 결과 저장·기존 활성 결과 보존'}
    save(run / 'manifest.json', manifest)
    state.update(status='계산 중', simulation_time_s=0, requested_duration_s=500, agent_count=request.agent_count)
    save(run / 'progress.json', state)
    started = time.perf_counter()
    result = simulate(source, config, request, fire_field=field)
    state.update(status='결과 검증 중', updated_at=stamp())
    save(run / 'progress.json', state)
    result['source']['artifact_sha256'] = manifest['source_sha256']
    result['input_config_sha256'] = manifest['config_sha256']
    result['implementation_sha256'] = signature
    result['computation'] = {'code_sha256': signature, 'kind': 'recomputed_stair_fire_evacuation',
                             'decision_revision': DECISION_REVISION, 'fds_directory': str(fds),
                             'requested_duration_s': 500, 'run_id': run.name}
    result_path = run / 'results.json'
    save(result_path, result, indent=None)
    assert result['summary']['count'] == len(result['agents']) == request.agent_count
    assert result['termination']['requested_duration_s'] == result['termination']['available_duration_s'] == 500
    assert result['summary']['all_evacuated'] or result['summary']['total_time_s'] == 500
    assert result['performance']['profile_inference_calls'] == 0
    assert result['fire']['metadata']['fields_sha256'] == fds_files['derived/fields.npz']
    assert not [p for p in result['passages'] if p['stair_id'] == 'A_E' and p['entry'] >= 50]
    assert [a['persona'] for a in result['agents']] == [a['persona'] for a in initial]
    for decision in result['decisions']:
        if decision['source'] == 'fallback':
            continue
        checked = validate_private({str(decision['agent_id']): decision.get('raw_model_choice', decision['model_choice'])},
                                   [decision['observation']])[0]
        assert checked['priority'] == decision['priority']
        if decision.get('execution_source') != 'stair_physical_constraint':
            assert checked['final_target'] == decision['final_target']
    assert station_signature() == signature
    assert all(sha(Path(path)) == digest for path, digest in preserved.items())
    assert all(sha(fds / name) == digest for name, digest in fds_files.items())
    fallback = [d for d in result['decisions'] if d['source'] == 'fallback']
    report = {'status': '계산 완료·미적용', 'finished_at': stamp(), 'wall_s': time.perf_counter() - started,
              'result_sha256': sha(result_path), 'summary': result['summary'],
              'termination': result['termination'], 'performance': result['performance'],
              'decision_sources': dict(Counter(d['source'] for d in result['decisions'])),
              'fallback_count': len(fallback), 'fallback_errors': dict(Counter(d.get('error', '') for d in fallback)),
              'existing_results_preserved': True, 'fds_files_preserved': True,
              'stair_closure_validation_passed': True, 'prepared_profiles_preserved': True}
    save(run / 'report.json', report)
    state.update(status=report['status'], simulation_time_s=result['summary']['total_time_s'],
                 summary=result['summary'], finished_at=report['finished_at'], updated_at=report['finished_at'])
    save(run / 'progress.json', state)
    print(json.dumps(report, ensure_ascii=False), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output-dir', type=Path, required=True)
    parser.add_argument('--agent-count', type=int, choices=(100, 200), default=100)
    parser.add_argument('--fds-dir', type=Path,
                        default=Path('output/fds/gaehwasan_stair_fire_20261106_peak50_500s'))
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    run, fds = args.output_dir.resolve(), args.fds_dir.resolve()
    if run.parent != root / 'output/simulation_runs' or not re.fullmatch(r'\d{8}T\d{6}', run.name):
        raise ValueError('새 실행 폴더는 output/simulation_runs/<UTC 실행 시각>이어야 합니다.')
    run.mkdir(parents=True, exist_ok=False)
    state = {'status': '사전 검증 중', 'started_at': stamp()}
    save(run / 'progress.json', state)
    with (run / 'run.log').open('w', encoding='utf-8') as log:
        stream = ProgressLog(sys.stdout, log, run, state)
        with redirect_stdout(stream), redirect_stderr(stream):
            try:
                execute(root, run, fds, state, args.agent_count)
            except BaseException as exc:
                state.update(status='실패', error=str(exc), finished_at=stamp())
                save(run / 'progress.json', state)
                traceback.print_exc()
                raise


if __name__ == '__main__':
    main()
