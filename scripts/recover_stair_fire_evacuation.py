"""보존 스냅샷·정상 판단 캐시로 200명·500초를 새 실행에 재계산한다.

--preflight는 표준 라이브러리로 파일만 읽으며 실행 폴더나 계산을 만들지 않는다.
원래 환경의 라이브러리 버전은 이전 manifest에 없으므로 동일성을 추정하지 않는다.
"""
import argparse
from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
import hashlib
import importlib.metadata
import importlib.util
import json
import os
from pathlib import Path
import platform
import re
import shutil
import stat
import sys
import threading
import time
import traceback

PREFIX_END = 476.0
PREFIX_COUNT = 3237
CACHE_SUBDIR = Path('private_strategy_v2/full_persona_traits_v3')


class RecoveryStopped(BaseException):
    """기존 개인 판단의 Exception→fallback 처리보다 바깥에서 실행을 중단한다."""


def require(condition, message):
    if not condition:
        raise RecoveryStopped(message)


def read(path):
    return json.loads(fs_path(path).read_bytes())


def logical_path(path):
    """기록과 포함 관계 검사는 일반 절대 경로로 유지한다."""
    value = str(path)
    if os.name == 'nt' and value.startswith('\\\\?\\UNC\\'):
        value = '\\\\' + value[8:]
    elif os.name == 'nt' and value.startswith('\\\\?\\'):
        value = value[4:]
    return Path(value)


def fs_path(path):
    """Windows 파일 접근에만 확장 경로를 적용해 260자 제한을 피한다."""
    path = logical_path(path).absolute()
    if os.name != 'nt':
        return path
    value = str(path)
    return Path('\\\\?\\UNC\\' + value[2:] if value.startswith('\\\\') else '\\\\?\\' + value)


def sha(path):
    with fs_path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def stamp():
    return datetime.now(timezone.utc).isoformat()


def save(path, value, indent=2):
    path = fs_path(path)
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=indent), encoding='utf-8')
    temporary.replace(path)


def inside(base, relative):
    base = logical_path(base)
    path = (base / relative).resolve()
    require(path.is_relative_to(base.resolve()), f'보존 폴더 밖의 경로입니다: {relative}')
    return path


def recorded_path(root, value):
    # Linux 컨테이너의 /app 경로도 호스트의 읽기 전용 사전 검사에서 찾는다.
    text = str(value).replace('\\', '/')
    return root / text[5:] if text.startswith('/app/') else Path(value).resolve()


def tree_hashes(directory):
    """열거·stat 실패를 누락으로 취급하지 않는다. 파일 연결도 허용하지 않는다."""
    directory = logical_path(directory).absolute()
    result = {}

    def enumeration_error(error):
        raise RecoveryStopped(f'보존 파일 열거에 실패했습니다: {error}') from error

    require(fs_path(directory).is_dir(), f'보존 디렉터리가 없습니다: {directory}')
    for current, folders, files in os.walk(fs_path(directory), onerror=enumeration_error, followlinks=False):
        current = Path(current)
        for name in folders:
            require(stat.S_ISDIR((current / name).lstat().st_mode), f'보존 자료에 디렉터리 연결이 있습니다: {name}')
        for name in files:
            path = current / name
            require(stat.S_ISREG(path.lstat().st_mode), f'보존 자료가 일반 파일이 아닙니다: {path}')
            relative = logical_path(path).relative_to(directory).as_posix()
            result[relative] = sha(path)
    return dict(sorted(result.items()))


def preflight(root, source_run):
    require(source_run.parent == root / 'output/simulation_runs', '원본 실행은 simulation_runs 바로 아래여야 합니다.')
    manifest = read(source_run / 'manifest.json')
    settings = manifest['settings']
    require(settings['agent_count'] == 200 and settings['duration_s'] == 500
            and settings['behavior_mode'] == 'qwen' and settings['fire_mode'] == 'fds'
            and settings['profile_method'] == 'full_persona', '원본이 200명·500초 요청과 다릅니다.')
    expected_inputs = {'persona_source.json': 'source_sha256', 'profiles.json': 'profiles_sha256',
                       'scenario.json': 'config_sha256', 'population_scenario.json': 'population_config_sha256',
                       'fds_scenario.json': 'fds_scenario_sha256'}
    for name, key in expected_inputs.items():
        require(sha(source_run / 'inputs' / name) == manifest[key], f'원본 입력 해시 불일치: {name}')
    for name, digest in manifest['input_files'].items():
        require(sha(inside(source_run / 'workspace', name)) == digest, f'원본 스냅샷 해시 불일치: {name}')
    runner_sha = sha(source_run / 'run.py')
    require(runner_sha == manifest['input_files']['scripts/run_stair_fire_evacuation.py'],
            '원래 실행 진입점이 보존 스냅샷과 다릅니다.')
    fds = recorded_path(root, manifest['fds_directory'])
    for name, digest in manifest['fds_files'].items():
        require(sha(inside(fds, name)) == digest, f'FDS 원본 해시 불일치: {name}')
    validation = read(source_run / 'inputs/fds_validation.json')
    require(validation['status'] == 'validated' and validation['time_end_s'] == 500, 'FDS 완료 검증이 없습니다.')
    require(validation['fields_sha256'] == manifest['fds_files']['derived/fields.npz']
            and validation['deck_sha256'] == sha(source_run / 'inputs/gaehwasan.fds'), 'FDS 보존 자료가 다릅니다.')
    require(sha(source_run / 'runtime_output/ollama/runtime_config.json')
            == sha(source_run / 'inputs/runtime_config.json'), '원래 추론 실행 설정이 달라졌습니다.')
    cache = source_run / 'decision_cache'
    cache_files = tree_hashes(cache)
    payloads = {Path(name).stem: name for name in cache_files
                if Path(name).parent == CACHE_SUBDIR and re.fullmatch(r'[0-9a-f]{64}\.json', Path(name).name)}
    require(len(payloads) == PREFIX_COUNT and len(cache_files) == PREFIX_COUNT * 2,
            '기대하는 정상 판단 3237건과 그 timing만 있어야 합니다. 실행 중 캐시 증가도 별도 검토가 필요합니다.')
    timings = {}
    for key, name in payloads.items():
        timing_name = str(CACHE_SUBDIR / f'{key}.timing.json').replace('\\', '/')
        require(timing_name in cache_files, f'판단 timing이 없습니다: {key}')
        payload, meta = read(cache / name), read(cache / timing_name)
        require(set(payload) == {str(meta['subject_agent_id'])}, f'개인 판단 식별자가 다릅니다: {key}')
        require(meta['cache_key'] == key and meta['source'] == 'ollama_live'
                and meta['context_people_count'] == 1, f'정상 단일 판단 캐시가 아닙니다: {key}')
        require(meta['model'] == manifest['model'] and meta['model_digest'] == manifest['model_digest']
                and meta['decision_revision'] == manifest['decision_revision']
                and meta['prompt_batch_size'] == 512
                and meta['runtime_profile'] == manifest['model_settings']['runtime_profile'],
                f'캐시의 모델·정책·추론 설정이 다릅니다: {key}')
        timings[key] = meta
    before = []
    for line in fs_path(source_run / 'run.log').read_text(encoding='utf-8').splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and 'private_decisions' in row and row['time_s'] < PREFIX_END:
            before.append(row)
    require(sum(row['private_decisions'] for row in before) == PREFIX_COUNT
            and not any(row['fallback'] for row in before), '원래 476초 이전 정상 판단 집계가 다릅니다.')
    require(len({row['time_s'] for row in before}) == len(before), '원래 판단 로그에 중복 시각이 있습니다.')
    config, original = read(source_run / 'inputs/scenario.json'), read(source_run / 'inputs/fds_scenario.json')
    require({k: v for k, v in config.items() if k != 'spawn_points'}
            == {k: v for k, v in original.items() if k != 'spawn_points'}, '배치 외 FDS 설정이 바뀌었습니다.')
    require(config['spawn_points'] == read(source_run / 'inputs/population_scenario.json')['spawn_points']
            and len(config['spawn_points']) == 200, '원본의 200명 시작 위치가 다릅니다.')
    runtime_files = tree_hashes(source_run / 'runtime_output')
    profile_root = Path('gaehwasan/private_profile_cache')
    full_root = profile_root / 'full_persona_traits_v3'
    profile_files = {name: digest for name, digest in runtime_files.items() if Path(name).is_relative_to(profile_root)}
    full_files = {name: digest for name, digest in profile_files.items() if Path(name).is_relative_to(full_root)}
    require(len(full_files) == 200, f'필수 전체 성향 캐시가 200개가 아닙니다: {len(full_files)}')
    people = sorted(read(source_run / 'inputs/persona_source.json')['variants']['C'], key=lambda a: a['agent_slot'])[:200]
    saved_profiles = {row['agent_id']: row['profile'] for row in read(source_run / 'inputs/profiles.json')['profiles']}
    required_profiles = {}
    for person in people:
        profile = saved_profiles[person['agent_id']]
        uuid = person['persona']['uuid']
        expected_parent = full_root / uuid / str(settings['experiment_seed'])
        candidates = [name for name in full_files if Path(name).parent == expected_parent
                      and re.fullmatch(r'[0-9a-f]{64}\.json', Path(name).name)]
        require(len(candidates) == 1, f'인물의 원본 성향 캐시를 정확히 하나 찾지 못했습니다: {uuid}')
        name = candidates[0]
        require(profile['uuid'] == uuid and profile['experiment_seed'] == settings['experiment_seed']
                and profile['model'] == {'name': manifest['model'], 'digest': manifest['model_digest']},
                f'인물·시드·모델과 성향 원본이 다릅니다: {uuid}')
        require(read(source_run / 'runtime_output' / name) == profile, f'보존 성향과 캐시 내용이 다릅니다: {uuid}')
        required_profiles[name] = full_files[name]
    require(len(required_profiles) == 200, '필수 성향 캐시 200명의 독립 검증이 완료되지 않았습니다.')
    preserved_paths = list((root / 'output/simulation_runs').glob('*/results.json'))
    preserved_paths += [root / 'output' / name for name in ('gaehwasan/results.json', 'latest/results.json',
                        'gaehwasan/private_verification/activation.json', 'gaehwasan/display_selection.json')]
    preserved = {str(p): sha(p) for p in preserved_paths if p.is_file()}
    missing_protected = []
    for entry in read(root / 'configs/result_retention.json')['protected_runs']:
        artifact = root / entry['path'] / 'results.json'
        if artifact.is_file():
            require(sha(artifact) == entry['result_sha256'], f'보호 결과 원본 해시가 다릅니다: {entry["run_id"]}')
        else:
            missing_protected.append(entry['run_id'])
    return {'manifest': manifest, 'manifest_sha256': sha(source_run / 'manifest.json'),
            'runner_sha256': runner_sha, 'fds': fds, 'timings': timings, 'cache_files': cache_files,
            'input_files': tree_hashes(source_run / 'inputs'),
            'runtime_files': runtime_files, 'runtime_profile_count': len(profile_files),
            'required_profile_files': required_profiles,
            'preserved_files': preserved, 'missing_protected_runs': missing_protected}


def copy_verified(source, target, files):
    for name, digest in files.items():
        origin, destination = inside(source, name), inside(target, name)
        require(sha(origin) == digest, f'복사 전에 원본이 바뀌었습니다: {name}')
        fs_path(destination.parent).mkdir(parents=True, exist_ok=True)
        shutil.copy2(fs_path(origin), fs_path(destination))
        require(sha(destination) == digest, f'보존 사본 해시 불일치: {name}')


def environment():
    return {'python': platform.python_version(), 'system': platform.system(), 'machine': platform.machine(),
            'python_hash_seed': os.environ.get('PYTHONHASHSEED'),
            'packages': {name: importlib.metadata.version(name)
                         for name in ('jupedsim', 'numpy', 'shapely', 'httpx', 'httpcore', 'pydantic')}}


def execute(root, source_run, run, plan, state, expected_environment):
    old = plan['manifest']
    workspace, inputs, runtime = run / 'workspace', run / 'inputs', run / 'runtime_output'
    copy_verified(source_run / 'workspace', workspace, old['input_files'])
    copy_verified(source_run / 'inputs', inputs, plan['input_files'])
    copy_verified(source_run / 'runtime_output', runtime, plan['runtime_files'])
    copy_verified(source_run / 'decision_cache', run / 'decision_cache', plan['cache_files'])
    shutil.copy2(fs_path(source_run / 'manifest.json'), fs_path(run / 'source_manifest.json'))
    shutil.copy2(fs_path(__file__), fs_path(run / 'recovery.py'))
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(workspace / 'src'))
    os.chdir(workspace)
    os.environ['PERSONA_EVAC_OUTPUT'] = str(fs_path(runtime))
    os.environ['PERSONA_EVAC_DECISION_CACHE'] = str(fs_path(run / 'decision_cache'))
    os.environ['PERSONA_EVAC_DECISION_WORKERS'] = '2'
    os.environ['PERSONA_EVAC_PROMPT_BATCH_SIZE'] = '512'

    from persona_evac.agent_policy import POLICY
    from persona_evac.integration.fds_environment import FireField, geometry_hash
    from persona_evac.integration.station import StationRequest, initialize_station
    from persona_evac.integration.station_dynamics import simulate
    from persona_evac.integration.private_agents import PrivateController
    from persona_evac.llm.ollama import LocalOllama
    from persona_evac.llm.private_decisions import PrivateDecisions, DECISION_REVISION, validate_private
    from persona_evac.persona.experimental_profile import ExperimentalProfiles
    from persona_evac.station_artifacts import station_signature

    current_environment = environment()
    if expected_environment is not None:
        require(current_environment == expected_environment, '지정한 참조 라이브러리 환경과 다릅니다.')
    save(run / 'environment.json', current_environment)
    signature = station_signature()
    require(signature == old['implementation_sha256'] and DECISION_REVISION == old['decision_revision'],
            '보존 계산 구현·판단 정책이 다릅니다.')
    request = StationRequest.model_validate(old['settings'])
    require(request.experiment_seed == POLICY['experiment_seed'], '실험 시드가 다릅니다.')
    source, config = read(inputs / 'persona_source.json'), read(inputs / 'scenario.json')
    require(geometry_hash(config) == geometry_hash(read(inputs / 'fds_scenario.json')), 'FDS 공간·화재 설정이 다릅니다.')
    field = FireField(config, plan['fds'] / 'derived', plan['fds'] / 'gaehwasan.fds')
    field.require_gases()
    require(field.offset == 0 and float(field.times[-1]) == 500, 'FDS 시간 범위가 다릅니다.')
    context, mutex, failed = threading.local(), threading.Lock(), threading.Event()
    prefix_keys, prefix_hits = set(), []
    prefix_record = {'passed': False, 'boundary_s': PREFIX_END, 'expected_count': PREFIX_COUNT}

    class GuardedLocal(LocalOllama):
        def generate(self, *args, **kwargs):
            require(not failed.is_set(), '다른 판단에서 복구 중단 조건이 발생했습니다.')
            now = getattr(context, 'simulation_time', None)
            require(now is not None and now >= PREFIX_END,
                    f'476초 이전 또는 성향 준비에서 새 추론이 요청되었습니다: {now}')
            return super().generate(*args, **kwargs)

    local = GuardedLocal()
    require(local.model == old['model'] and local.digest == old['model_digest']
            and local.settings == old['model_settings'], '원래 모델·가중치·추론 실행 설정과 다릅니다.')
    initial = initialize_station(source, config, request)['agents']
    profiles = ExperimentalProfiles(fs_path(runtime / 'gaehwasan/private_profile_cache'), local,
                                    seed=request.experiment_seed, method=request.profile_method)
    prepared = profiles.prepare(initial, cache_only=True)
    saved_profiles = {row['agent_id']: row['profile'] for row in read(inputs / 'profiles.json')['profiles']}
    require(all(prepared[a['agent_id']] == saved_profiles[a['source_agent_id']] for a in initial),
            '보존 성향 프로필과 재사용 캐시가 다릅니다.')

    def verify_prefix(now):
        if prefix_record['passed']:
            return
        require(len(prefix_hits) == PREFIX_COUNT and prefix_keys == set(plan['timings']),
                '476초 이전의 캐시 3237개가 정확히 한 번씩 재현되지 않았습니다.')
        require(not local.attempts and not local.calls, '정상 구간 재현 중 새 추론이 있었습니다.')
        prefix_record.update(passed=True, verified_at=stamp(), next_simulation_time_s=now,
                             hits=len(prefix_hits), new_inference_calls=0, fallback_count=0,
                             coverage='모든 원래 캐시키와 모델 입력 해시·개인 ID가 정확히 한 번 일치. 전체 물리 궤적의 원본 대조는 아님.')
        save(run / 'prefix_validation.json', prefix_record)
        save(run / 'prefix_hits.json', prefix_hits)
        state.update(status='정상 구간 재현 완료·새 판단 계산 중', simulation_time_s=now, updated_at=stamp())
        save(run / 'progress.json', state)
        print(json.dumps({'복구_정상구간_검증': prefix_record}, ensure_ascii=False), flush=True)

    class StrictDecisions(PrivateDecisions):
        def decide(self, observations):
            require(len(observations) == 1, '개인별 판단 형식이 아닙니다.')
            now = observations[0]['time_s']
            context.simulation_time = now
            try:
                require(not failed.is_set(), '다른 판단에서 복구 중단 조건이 발생했습니다.')
                with mutex:
                    if now >= PREFIX_END:
                        verify_prefix(now)
                choices, meta = super().decide(observations)
                if now < PREFIX_END:
                    with mutex:
                        key = meta['cache_key']
                        require(meta['source'] == 'ollama_cache' and key in plan['timings'] and key not in prefix_keys,
                                f'정상 구간에 새 판단·알 수 없는 캐시·중복 캐시가 있습니다: {now}, {key}')
                        original = plan['timings'][key]
                        for name in ('input_sha256', 'subject_agent_id', 'subject_uuid', 'model_digest'):
                            require(meta[name] == original[name], f'정상 구간 캐시 근거가 다릅니다: {name}')
                        prefix_keys.add(key)
                        prefix_hits.append({'time_s': now, 'agent_id': meta['subject_agent_id'],
                                            'cache_key': key, 'input_sha256': meta['input_sha256']})
                return choices, meta
            except BaseException as exc:
                failed.set()
                if not isinstance(exc, Exception):
                    raise
                # 실패한 새 추론도 기존 controller의 기본 행동으로 바꾸지 않는다.
                raise RecoveryStopped(f'{now}초 개인 판단 복구를 중단했습니다: {type(exc).__name__}: {exc}') from exc
            finally:
                context.simulation_time = None

    original_decide_one = PrivateController._decide_one

    def reject_controller_fallback(controller, observation):
        outcome = original_decide_one(controller, observation)
        if outcome[1]['source'] == 'fallback':
            failed.set()
            raise RecoveryStopped(f"{observation['time_s']}초 controller 검증에서 기본 행동 대체가 발생했습니다.")
        return outcome

    # 성공 경로는 원래 함수를 그대로 사용하며 fallback만 이 복구 실행에서 중단한다.
    PrivateController._decide_one = reject_controller_fallback

    provider = StrictDecisions(fs_path(run / 'decision_cache'), local=local, prompt_batch_size=512)
    recovery = {'source_run': str(source_run), 'source_manifest_sha256': plan['manifest_sha256'],
                'original_runner_sha256': plan['runner_sha256'], 'entrypoint_sha256': sha(run / 'recovery.py'),
                'reused_cache_files': plan['cache_files'], 'reused_cache_count': PREFIX_COUNT,
                'runtime_files': plan['runtime_files'], 'runtime_profile_count': plan['runtime_profile_count'],
                'required_profile_files': plan['required_profile_files'],
                'strict_cache_before_s': PREFIX_END, 'physics_recomputed_from_s': 0,
                'original_library_versions_recorded': False,
                'library_reference_compared': expected_environment is not None,
                'library_verification_limit': '원래 실행에 라이브러리 버전 기록이 없다. 참조 환경 비교 및 캐시 구간 일치는 전체 궤적 동일성 증명이 아니다.',
                'missing_protected_runs': plan['missing_protected_runs']}
    manifest = {**old, 'started_at': state['started_at'], 'fds_directory': str(plan['fds']),
                'preserved_files': plan['preserved_files'], 'recovery': recovery,
                'environment': current_environment,
                'decision_cache': '정상 원본 3237개 별도 복사·476초 이전 엄격 검증·그 이후 새 추론',
                'activation_policy': '복구 재계산을 새 실행에 저장·기존 실행과 활성 결과 보존'}
    save(run / 'manifest.json', manifest)
    save(run / 'prefix_validation.json', prefix_record)
    state.update(status='정상 판단 캐시로 재계산 중', simulation_time_s=0, requested_duration_s=500, agent_count=200)
    save(run / 'progress.json', state)
    started = time.perf_counter()
    result = simulate(source, config, request, decision_provider=provider, fire_field=field)
    with mutex:
        verify_prefix(result['summary']['total_time_s'])
    require(not any(d['source'] == 'fallback' for d in result['decisions']), '복구 결과에 기본 행동 대체가 있습니다.')
    require(result['summary']['count'] == len(result['agents']) == 200
            and result['termination']['requested_duration_s'] == result['termination']['available_duration_s'] == 500,
            '복구 결과의 인원 또는 계산 시간이 다릅니다.')
    require(result['summary']['all_evacuated'] or result['summary']['total_time_s'] == 500,
            '미대피 인원이 있는데 500초 전에 계산이 끝났습니다.')
    require(result['performance']['profile_inference_calls'] == 0, '보존 성향을 다시 추론했습니다.')
    require(not [p for p in result['passages'] if p['stair_id'] == 'A_E' and p['entry'] >= 50],
            '50초 이후 차단 계단에 새로 진입했습니다.')
    require([a['persona'] for a in result['agents']] == [a['persona'] for a in initial], '원본 인물이 달라졌습니다.')
    for decision in result['decisions']:
        checked = validate_private({str(decision['agent_id']): decision.get('raw_model_choice', decision['model_choice'])},
                                   [decision['observation']])[0]
        require(checked['priority'] == decision['priority'], '판단 전략 검증이 다릅니다.')
        if decision.get('execution_source') != 'stair_physical_constraint':
            require(checked['final_target'] == decision['final_target'], '판단 목표 검증이 다릅니다.')
    for path, digest in plan['preserved_files'].items():
        require(sha(Path(path)) == digest, f'기존 결과가 바뀌었습니다: {path}')
    for directory, files in ((source_run / 'decision_cache', plan['cache_files']),
                             (source_run / 'inputs', plan['input_files']),
                             (source_run / 'workspace', old['input_files']),
                             (plan['fds'], old['fds_files'])):
        for name, digest in files.items():
            require(sha(inside(directory, name)) == digest, f'보존 원본이 달라졌습니다: {name}')
    require(station_signature() == signature, '계산 중 스냅샷 코드가 달라졌습니다.')
    result['source']['artifact_sha256'] = manifest['source_sha256']
    result['input_config_sha256'] = manifest['config_sha256']
    result['implementation_sha256'] = signature
    result['computation'] = {'code_sha256': signature, 'kind': 'recovered_stair_fire_with_verified_cache_prefix',
                             'decision_revision': DECISION_REVISION, 'fds_directory': str(plan['fds']),
                             'requested_duration_s': 500, 'run_id': run.name, 'recovery_source_run': source_run.name}
    save(run / 'results.json', result, indent=None)
    report = {'status': '계산 완료·미적용', 'finished_at': stamp(), 'wall_s': time.perf_counter() - started,
              'result_sha256': sha(run / 'results.json'), 'summary': result['summary'],
              'termination': result['termination'], 'performance': result['performance'],
              'decision_sources': dict(Counter(d['source'] for d in result['decisions'])),
              'fallback_count': 0, 'fallback_errors': {}, 'existing_results_preserved': True,
              'fds_files_preserved': True, 'stair_closure_validation_passed': True,
              'prepared_profiles_preserved': True, 'recovery_prefix_validation': prefix_record,
              'original_library_versions_recorded': False, 'library_reference_compared': expected_environment is not None}
    save(run / 'report.json', report)
    state.update(status=report['status'], simulation_time_s=result['summary']['total_time_s'],
                 summary=result['summary'], finished_at=report['finished_at'], updated_at=report['finished_at'])
    save(run / 'progress.json', state)
    print(json.dumps(report, ensure_ascii=False), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source-run', type=Path, required=True)
    parser.add_argument('--output-dir', type=Path)
    parser.add_argument('--expected-environment', type=Path)
    parser.add_argument('--preflight', action='store_true')
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    source_run = args.source_run.resolve()
    run = args.output_dir.resolve() if args.output_dir else None
    if run is not None:
        retention = read(root / 'configs/result_retention.json')
        protected = retention['protected_runs']
        forbidden_roots = [source_run, *((root / entry['path']).resolve() for entry in protected)]
        require(run.name not in {entry['run_id'] for entry in protected}
                and all(not run.is_relative_to(path) and not path.is_relative_to(run)
                        for path in forbidden_roots),
                '보호 실행 또는 원본 실행의 경로·하위·상위에는 복구 결과를 만들 수 없습니다.')
        require(run.parent == root / 'output/simulation_runs' and re.fullmatch(r'\d{8}T\d{6}', run.name)
                and not run.exists(), '대상은 존재하지 않는 새 UTC 실행 폴더여야 합니다.')
    require(args.preflight or run is not None, '계산에는 --output-dir이 필요합니다.')
    plan = preflight(root, source_run)
    expected_environment = read(args.expected_environment) if args.expected_environment else None
    if args.preflight:
        print(json.dumps({'passed': True, 'source_run': str(source_run), 'new_execution_started': False,
                          'files_written': False, 'reusable_decisions': len(plan['timings']),
                          'runtime_files': len(plan['runtime_files']),
                          'runtime_profile_files': plan['runtime_profile_count'],
                          'required_full_profiles': len(plan['required_profile_files']),
                          'strict_cache_before_s': PREFIX_END, 'missing_protected_runs': plan['missing_protected_runs'],
                          'scope': '파일·해시·원본 정상 판단 집계. 모델 연결·라이브러리·물리 재현은 실행 시 별도 확인.'}, ensure_ascii=False))
        return
    run.mkdir(parents=True, exist_ok=False)
    shutil.copy2(fs_path(source_run / 'run.py'), fs_path(run / 'source_run.py'))
    require(sha(run / 'source_run.py') == plan['runner_sha256'], '원래 실행 진입점 보존에 실패했습니다.')
    # 원래 실행의 진행 기록 형식을 그대로 사용하되 원래 main/execute는 호출하지 않는다.
    spec = importlib.util.spec_from_file_location('preserved_stair_fire_runner', run / 'source_run.py')
    runner = importlib.util.module_from_spec(spec)
    sys.dont_write_bytecode = True
    spec.loader.exec_module(runner)
    state = {'status': '복구 사전 검증 중', 'started_at': stamp(), 'source_run': source_run.name}
    save(run / 'progress.json', state)
    with (run / 'run.log').open('w', encoding='utf-8') as log:
        stream = runner.ProgressLog(sys.stdout, log, run, state)
        with redirect_stdout(stream), redirect_stderr(stream):
            try:
                execute(root, source_run, run, plan, state, expected_environment)
            except BaseException as exc:
                state.update(status='복구 중단', error=str(exc), finished_at=stamp())
                save(run / 'progress.json', state)
                traceback.print_exc()
                raise


if __name__ == '__main__':
    main()
