"""보존된 3271개 정상 판단만 사용하고 결과를 스트리밍 체크포인트로 보존한다.

계산 소스는 원본 스냅샷 그대로다. 이 진입점은 캐시 검증·메모리 수거·저장만 감싼다.
--finalize-only는 완성된 미검증 체크포인트의 검사와 승격만 수행하며 추론하지 않는다.
"""
import argparse
import ast
from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
import gc
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
import time
import traceback
import weakref

EXPECTED_COUNT = 3271
BUFFER_SIZE = 1024 * 1024
sys.dont_write_bytecode = True


class RecoveryStopped(BaseException):
    pass


def require(condition, message):
    if not condition:
        raise RecoveryStopped(message)


def access(path):
    value = str(Path(path).absolute())
    if os.name == 'nt' and not value.startswith('\\\\?\\'):
        value = '\\\\?\\UNC\\' + value[2:] if value.startswith('\\\\') else '\\\\?\\' + value
    return Path(value)


def sha(path):
    with access(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def read(path):
    with access(path).open('r', encoding='utf-8') as stream:
        return json.load(stream)


def stamp():
    return datetime.now(timezone.utc).isoformat()


def save(path, value, indent=2, *, overwrite=True):
    """전체 JSON 문자열을 만들지 않는다. 완성·fsync 후에만 대상 파일로 바꾼다."""
    path = access(path)
    temporary = path.with_suffix(path.suffix + '.partial')
    require(overwrite or not path.exists() and not temporary.exists(), f'기존 체크포인트를 덮어쓸 수 없습니다: {path}')
    with temporary.open('w', encoding='utf-8', newline='', buffering=BUFFER_SIZE) as stream:
        json.dump(value, stream, ensure_ascii=False, indent=indent)
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path)


def memory():
    result = {}
    if sys.platform.startswith('linux'):
        import resource
        result['peak_rss_bytes'] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024
        for line in Path('/proc/self/status').read_text().splitlines():
            if line.startswith(('VmRSS:', 'VmHWM:')):
                result[line.split(':')[0] + '_bytes'] = int(line.split()[1]) * 1024
        path = Path('/sys/fs/cgroup/memory.current')
        if path.exists():
            result['cgroup_memory_current_bytes'] = int(path.read_text())
    elif os.name == 'nt':
        import ctypes
        from ctypes import wintypes
        class Counters(ctypes.Structure):
            _fields_ = [('cb', wintypes.DWORD), ('PageFaultCount', wintypes.DWORD)] + [
                (name, ctypes.c_size_t) for name in ('PeakWorkingSetSize', 'WorkingSetSize',
                'QuotaPeakPagedPoolUsage', 'QuotaPagedPoolUsage', 'QuotaPeakNonPagedPoolUsage',
                'QuotaNonPagedPoolUsage', 'PagefileUsage', 'PeakPagefileUsage')]
        data = Counters()
        data.cb = ctypes.sizeof(data)
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        psapi = ctypes.WinDLL('psapi', use_last_error=True)
        kernel.GetCurrentProcess.restype = wintypes.HANDLE
        psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
        if psapi.GetProcessMemoryInfo(kernel.GetCurrentProcess(), ctypes.byref(data), data.cb):
            result.update(peak_rss_bytes=data.PeakWorkingSetSize, VmRSS_bytes=data.WorkingSetSize)
    return result


class Stages:
    def __init__(self, run, state):
        self.run, self.state = run, state

    def event(self, stage, **detail):
        row = {'at': stamp(), 'stage': stage, **memory(), **detail}
        with access(self.run / 'stages.jsonl').open('a', encoding='utf-8') as stream:
            stream.write(json.dumps(row, ensure_ascii=False) + '\n')
            stream.flush()
            os.fsync(stream.fileno())
        self.state.update(status=stage, updated_at=row['at'])
        save(self.run / 'progress.json', self.state)
        print(json.dumps(row, ensure_ascii=False), flush=True)


def load_module(path, name):
    spec = importlib.util.spec_from_file_location(name, access(path))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def source_helpers(source_run):
    manifest = read(source_run / 'manifest.json')
    expected = manifest['recovery']['entrypoint_sha256']
    require(sha(source_run / 'recovery.py') == expected, '원래 복구 진입점의 해시가 다릅니다.')
    return load_module(source_run / 'recovery.py', 'verified_recovery_support'), manifest


def check_target(root, source_run, run):
    protected = read(root / 'configs/result_retention.json')['protected_runs']
    paths = [source_run, *((root / p['path']).resolve() for p in protected)]
    require(run.parent == root / 'output/simulation_runs' and re.fullmatch(r'\d{8}T\d{6}', run.name)
            and not run.exists() and run.name not in {p['run_id'] for p in protected}
            and all(not run.is_relative_to(p) and not p.is_relative_to(run) for p in paths),
            '대상은 원본·보호 경로와 겹치지 않는 새 UTC 실행 폴더여야 합니다.')


def check_analysis_target(root, directory):
    retention = read(root / 'configs/result_retention.json')
    protected = retention['protected_runs']
    protected_paths = [(root / p['path']).resolve() for p in protected]
    if retention.get('protected_recovery_evidence'):
        protected_paths.append((root / retention['protected_recovery_evidence']).resolve())
    require(directory.is_relative_to(root / 'output/analysis') and not directory.exists()
            and directory.name not in {p['run_id'] for p in protected}
            and all(not directory.is_relative_to(p) and not p.is_relative_to(directory) for p in protected_paths),
            '검사는 보호 경로와 겹치지 않는 output/analysis 안의 새 폴더가 필요합니다.')


def preflight(root, source_run):
    require(source_run.parent == root / 'output/simulation_runs', '원본 실행 경로가 올바르지 않습니다.')
    h, manifest = source_helpers(source_run)
    rec = manifest['recovery']
    original = read(source_run / 'source_manifest.json')
    require(sha(source_run / 'source_manifest.json') == rec['source_manifest_sha256'], '원본 manifest 연결이 다릅니다.')
    origin_run = h.recorded_path(root, rec['source_run'])
    require(sha(origin_run / 'manifest.json') == rec['source_manifest_sha256'], '최초 실행 manifest가 바뀌었습니다.')
    require(sha(source_run / 'source_run.py') == rec['original_runner_sha256']
            == sha(origin_run / 'run.py') == original['input_files']['scripts/run_stair_fire_evacuation.py'],
            '원래 실행 진입점 연결이 다릅니다.')
    for key in ('settings', 'input_files', 'source_sha256', 'profiles_sha256', 'config_sha256',
                'population_config_sha256', 'fds_scenario_sha256', 'fds_files', 'model', 'model_digest',
                'model_settings', 'implementation_sha256', 'decision_revision'):
        require(manifest[key] == original[key], f'최초 계산과 복구의 입력·정책이 다릅니다: {key}')
    settings = manifest['settings']
    require(settings['agent_count'] == 200 and settings['duration_s'] == 500
            and settings['behavior_mode'] == 'qwen' and settings['fire_mode'] == 'fds'
            and settings['profile_method'] == 'full_persona', '200명·500초 조건이 아닙니다.')
    source_files = h.tree_hashes(source_run)
    for name, digest in manifest['input_files'].items():
        require(source_files.get('workspace/' + name) == digest, f'보존 계산 소스가 다릅니다: {name}')
    expected_inputs = {'persona_source.json': 'source_sha256', 'profiles.json': 'profiles_sha256',
                       'scenario.json': 'config_sha256', 'population_scenario.json': 'population_config_sha256',
                       'fds_scenario.json': 'fds_scenario_sha256'}
    for name, key in expected_inputs.items():
        require(source_files['inputs/' + name] == manifest[key], f'보존 입력이 다릅니다: {name}')
    fds = h.recorded_path(root, manifest['fds_directory'])
    for name, digest in manifest['fds_files'].items():
        require(sha(h.inside(fds, name)) == digest, f'FDS 원본이 다릅니다: {name}')
    require(source_files['runtime_output/ollama/runtime_config.json'] == source_files['inputs/runtime_config.json'],
            '추론 실행 설정이 다릅니다.')
    cache_files = {k[len('decision_cache/'):]: v for k, v in source_files.items() if k.startswith('decision_cache/')}
    payloads = {Path(k).stem: k for k in cache_files if Path(k).parent == h.CACHE_SUBDIR
                and re.fullmatch(r'[0-9a-f]{64}\.json', Path(k).name)}
    require(len(payloads) == EXPECTED_COUNT and len(cache_files) == EXPECTED_COUNT * 2,
            '정상 판단 3271개와 timing 파일이 정확히 필요합니다.')
    timings = {}
    for key, name in payloads.items():
        timing = (h.CACHE_SUBDIR / (key + '.timing.json')).as_posix()
        require(timing in cache_files, f'timing이 없습니다: {key}')
        payload, meta = read(source_run / 'decision_cache' / name), read(source_run / 'decision_cache' / timing)
        require(set(payload) == {str(meta['subject_agent_id'])} and meta['cache_key'] == key
                and meta['source'] == 'ollama_live' and meta['context_people_count'] == 1,
                f'정상 개인 판단 캐시가 아닙니다: {key}')
        require(meta['model'] == manifest['model'] and meta['model_digest'] == manifest['model_digest']
                and meta['decision_revision'] == manifest['decision_revision'] and meta['prompt_batch_size'] == 512
                and meta['runtime_profile'] == manifest['model_settings']['runtime_profile'], '캐시 추론 설정이 다릅니다.')
        timings[key] = meta
    logs = []
    for line in access(source_run / 'run.log').read_text(encoding='utf-8').splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and 'private_decisions' in row:
            logs.append(row)
    require(sum(x['private_decisions'] for x in logs) == EXPECTED_COUNT and not any(x['fallback'] for x in logs)
            and max(x['time_s'] for x in logs) == 499 and len({x['time_s'] for x in logs}) == len(logs),
            '원본 정상 판단의 시각·건수·기본 행동 대체 집계가 다릅니다.')
    runtime_files = {k[len('runtime_output/'):]: v for k, v in source_files.items() if k.startswith('runtime_output/')}
    required_profiles = rec['required_profile_files']
    require(len(required_profiles) == 200 and all(runtime_files.get(k) == v for k, v in required_profiles.items()),
            '보존된 필수 성향 200개가 다릅니다.')
    paths = list((root / 'output/simulation_runs').glob('*/results.json')) + [root / 'output' / p for p in
             ('gaehwasan/results.json', 'latest/results.json', 'gaehwasan/display_selection.json',
              'gaehwasan/private_verification/activation.json')]
    preserved = {str(p): sha(p) for p in paths if p.is_file()}
    missing = []
    for entry in read(root / 'configs/result_retention.json')['protected_runs']:
        p = root / entry['path'] / 'results.json'
        if p.is_file():
            require(sha(p) == entry['result_sha256'], '보호 결과의 원본 해시가 다릅니다.')
        else:
            missing.append(entry['run_id'])
    return h, {'manifest': manifest, 'source_files': source_files, 'timings': timings, 'cache_files': cache_files,
               'runtime_files': runtime_files, 'fds': fds, 'preserved_files': preserved,
               'source_environment': read(source_run / 'environment.json'), 'missing_protected_runs': missing}


def configure_snapshot(run, h):
    sys.path.insert(0, str(access(run / 'workspace/src')))
    os.chdir(access(run / 'workspace'))
    os.environ['PERSONA_EVAC_OUTPUT'] = str(access(run / 'runtime_output'))
    os.environ['PERSONA_EVAC_DECISION_CACHE'] = str(access(run / 'decision_cache'))
    os.environ['PERSONA_EVAC_DECISION_WORKERS'] = '2'
    os.environ['PERSONA_EVAC_PROMPT_BATCH_SIZE'] = '512'
    require(h.environment() == read(run / 'environment.json'), '원래 Linux 라이브러리 환경과 다릅니다.')


def execute(root, source_run, run, h, plan, stages):
    old = plan['manifest']
    for folder, files in (('workspace', old['input_files']), ('runtime_output', plan['runtime_files']),
                          ('decision_cache', plan['cache_files']),
                          ('inputs', {k[7:]: v for k, v in plan['source_files'].items() if k.startswith('inputs/')})):
        h.copy_verified(source_run / folder, run / folder, files)
    for original, target in (('recovery.py', 'source_recovery.py'), ('source_run.py', 'source_run.py'),
                             ('manifest.json', 'source_manifest.json'), ('source_manifest.json', 'original_manifest.json')):
        shutil.copy2(access(source_run / original), access(run / target))
    shutil.copy2(access(__file__), access(run / 'recovery_cached.py'))
    postprocessing_files = {}
    for source_name, target_name in (('audit_stair_fire_evacuation.py', 'audit_entrypoint.py'),
                                     ('build_saved_run_replay.py', 'builder_entrypoint.py'),
                                     ('build_pages.py', 'postprocessing/build_pages.py')):
        target = run / target_name
        access(target.parent).mkdir(exist_ok=True)
        shutil.copy2(access(root / 'scripts' / source_name), access(target))
        postprocessing_files[target_name] = sha(target)
    for name, function_name in (('audit_entrypoint.py', 'inspect'), ('builder_entrypoint.py', 'build')):
        tree = ast.parse(access(run / name).read_text(encoding='utf-8'))
        function = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == function_name)
        require(any(argument.arg == 'result' for argument in [*function.args.args, *function.args.kwonlyargs]),
                f'후속 처리의 결과 객체 전달 API가 없습니다: {name}')
    save(run / 'environment.json', plan['source_environment'])
    configure_snapshot(run, h)
    from persona_evac.integration.station import StationRequest, initialize_station
    from persona_evac.integration.station_dynamics import simulate
    from persona_evac.integration.private_agents import PrivateController
    from persona_evac.integration.fds_environment import FireField, geometry_hash, _stair_path_metrics
    from persona_evac.llm.ollama import LocalOllama
    from persona_evac.llm.private_decisions import PrivateDecisions
    from persona_evac.persona.experimental_profile import ExperimentalProfiles
    from persona_evac.station_artifacts import station_signature
    require(station_signature() == old['implementation_sha256'], '계산 소스 서명이 다릅니다.')
    source, config = read(run / 'inputs/persona_source.json'), read(run / 'inputs/scenario.json')
    require(geometry_hash(config) == geometry_hash(read(run / 'inputs/fds_scenario.json')), 'FDS 공간이 다릅니다.')
    request = StationRequest.model_validate(old['settings'])
    lock, failed, seen, hits = threading.Lock(), threading.Event(), set(), []

    class NoInferenceLocal(LocalOllama):
        def generate(self, *args, **kwargs):
            failed.set()
            raise RecoveryStopped('새 추론은 금지되어 있습니다. 정상 캐시 재현이 중단되었습니다.')

    local = NoInferenceLocal()
    require(local.model == old['model'] and local.digest == old['model_digest'] and local.settings == old['model_settings'],
            '모델·가중치·추론 설정이 다릅니다.')
    initial = initialize_station(source, config, request)['agents']
    profiles = ExperimentalProfiles(access(run / 'runtime_output/gaehwasan/private_profile_cache'), local,
                                    seed=request.experiment_seed, method=request.profile_method)
    prepared = profiles.prepare(initial, cache_only=True)
    saved = {x['agent_id']: x['profile'] for x in read(run / 'inputs/profiles.json')['profiles']}
    require(all(prepared[a['agent_id']] == saved[a['source_agent_id']] for a in initial), '보존 성향이 다릅니다.')

    class CachedDecisions(PrivateDecisions):
        def decide(self, observations):
            try:
                require(not failed.is_set() and len(observations) == 1, '캐시 검증 실패 또는 단일 판단 형식 오류입니다.')
                choices, meta = super().decide(observations)
                with lock:
                    key = meta['cache_key']
                    require(meta['source'] == 'ollama_cache' and key in plan['timings'] and key not in seen,
                            f'캐시 누락·중복·새 판단입니다: {key}')
                    for name in ('input_sha256', 'subject_agent_id', 'subject_uuid', 'model_digest'):
                        require(meta[name] == plan['timings'][key][name], f'원래 판단 근거가 다릅니다: {name}')
                    seen.add(key)
                    hits.append({'time_s': observations[0]['time_s'], 'agent_id': meta['subject_agent_id'],
                                 'cache_key': key, 'input_sha256': meta['input_sha256']})
                return choices, meta
            except BaseException as exc:
                failed.set()
                if not isinstance(exc, Exception):
                    raise
                raise RecoveryStopped(f'캐시 판단 검증이 실패했습니다: {exc}') from exc

    original_one, original_finalize, original_replay = PrivateController._decide_one, PrivateController.finalize, FireField.replay

    def no_fallback(controller, observation):
        result = original_one(controller, observation)
        if result[1]['source'] == 'fallback':
            failed.set()
            raise RecoveryStopped('controller에서 기본 행동으로 대체했습니다.')
        return result

    def logged_finalize(controller, now):
        stages.event('개인 기록 마무리 시작', simulation_time_s=now)
        result = original_finalize(controller, now)
        for name in ('_static_ray_covered', '_static_wall_face', '_static_landmark_link', '_observer_point'):
            cache = getattr(controller.sensor, name, None)
            if hasattr(cache, 'cache_clear'):
                cache.cache_clear()
        stages.event('개인 기록 마무리 완료', simulation_time_s=now)
        return result

    def logged_replay(field, *args, **kwargs):
        stages.event('화재 재생 자료 생성 시작')
        result = original_replay(field, *args, **kwargs)
        stages.event('화재 재생 자료 생성 완료')
        return result

    PrivateController._decide_one, PrivateController.finalize, FireField.replay = no_fallback, logged_finalize, logged_replay
    provider = CachedDecisions(access(run / 'decision_cache'), local=local, prompt_batch_size=512)
    field = FireField(config, plan['fds'] / 'derived', plan['fds'] / 'gaehwasan.fds')
    field.require_gases()
    require(field.offset == 0 and float(field.times[-1]) == 500, 'FDS 시간 범위가 다릅니다.')
    field_reference = weakref.ref(field)
    recovery = {'source_run': str(source_run), 'source_manifest_sha256': sha(source_run / 'manifest.json'),
                'source_entrypoint_sha256': sha(source_run / 'recovery.py'),
                'source_original_manifest_sha256': sha(source_run / 'source_manifest.json'),
                'original_runner_sha256': sha(source_run / 'source_run.py'),
                'entrypoint_sha256': sha(run / 'recovery_cached.py'), 'cache_count': EXPECTED_COUNT,
                'new_inference_allowed': False, 'source_files': plan['source_files'],
                'cache_files': plan['cache_files'], 'missing_protected_runs': plan['missing_protected_runs'],
                'library_environment_matches_source': True,
                'scope': '동일 frozen 물리·판단 구현과 전체 정상 캐시. 저장·단계 기록·계산 후 순수 캐시 수거만 감쌈.'}
    manifest = {**old, 'started_at': stages.state['started_at'], 'fds_directory': str(plan['fds']),
                'recovery': recovery, 'preserved_files': plan['preserved_files'], 'environment': h.environment(),
                'computation_mode': 'complete_cache_checkpoint',
                'postprocessing_files': postprocessing_files,
                'decision_cache': '정상 3271개 전용 사본·각 키 정확히 한 번·새 추론 금지'}
    save(run / 'manifest.json', manifest)
    stages.event('정상 캐시로 물리 계산 시작', simulation_time_s=0)
    started = time.perf_counter()
    result = simulate(source, config, request, decision_provider=provider, fire_field=field)
    stages.event('물리 계산 반환 완료', simulation_time_s=result['summary']['total_time_s'])
    require(seen == set(plan['timings']) and len(hits) == EXPECTED_COUNT and not local.calls and not local.attempts,
            '정상 캐시 3271개 정확히 한 번·새 추론 0건 조건이 다릅니다.')
    save(run / 'cache_hits.json', hits)
    save(run / 'cache_validation.json', {'passed': True, 'hits': len(hits), 'unique_keys': len(seen),
                                        'new_inference_calls': 0, 'fallback_count': 0})
    result['source']['artifact_sha256'] = manifest['source_sha256']
    result['input_config_sha256'] = manifest['config_sha256']
    result['implementation_sha256'] = manifest['implementation_sha256']
    result['computation'] = {'code_sha256': manifest['implementation_sha256'],
                             'kind': 'recovered_with_complete_cache_and_streamed_checkpoint',
                             'decision_revision': manifest['decision_revision'], 'run_id': run.name,
                             'recovery_source_run': source_run.name, 'requested_duration_s': 500}
    del field
    _stair_path_metrics.cache_clear()
    collected = gc.collect()
    stages.event('계산용 메모리 수거 완료', gc_collected=collected, fds_object_released=field_reference() is None)
    stages.event('미검증 결과 스트리밍 저장 시작')
    save(run / 'results.unverified.json', result, indent=None, overwrite=False)
    checkpoint = {'status': '완성·미검증', 'completed_at': stamp(), 'artifact_sha256': sha(run / 'results.unverified.json'),
                  'manifest_sha256': sha(run / 'manifest.json'), 'summary': result['summary'],
                  'simulation_time_s': result['summary']['total_time_s'], 'wall_s': time.perf_counter() - started,
                  'cache_validation_sha256': sha(run / 'cache_validation.json')}
    save(run / 'checkpoint.json', checkpoint)
    stages.event('미검증 결과 체크포인트 완료', artifact_sha256=checkpoint['artifact_sha256'])
    verify_and_promote(root, run, h, stages, result)


def verify_preserved_files(root, run, h, manifest):
    """새 사본과 원본 출처를 모두 대조한다. 결과 읽기·계산·파일 쓰기는 하지 않는다."""
    source_run = h.recorded_path(root, manifest['recovery']['source_run'])
    require(sha(run / 'recovery_cached.py') == manifest['recovery']['entrypoint_sha256'], '보존한 복구 진입점이 다릅니다.')
    lineage = {'source_recovery.py': 'source_entrypoint_sha256', 'source_manifest.json': 'source_manifest_sha256',
               'source_run.py': 'original_runner_sha256', 'original_manifest.json': 'source_original_manifest_sha256'}
    for name, key in lineage.items():
        require(sha(run / name) == manifest['recovery'][key], f'보존한 실행 출처 사본이 다릅니다: {name}')
    for name, digest in manifest.get('postprocessing_files', {}).items():
        require(sha(h.inside(run, name)) == digest, f'보존한 후속 처리 코드가 다릅니다: {name}')
    prior = read(run / 'source_manifest.json')
    origin = h.recorded_path(root, prior['recovery']['source_run'])
    require(sha(origin / 'manifest.json') == manifest['recovery']['source_original_manifest_sha256']
            and sha(origin / 'run.py') == manifest['recovery']['original_runner_sha256'], '최초 실행 출처가 바뀌었습니다.')
    input_copies = {k[7:]: v for k, v in manifest['recovery']['source_files'].items() if k.startswith('inputs/')}
    runtime_copies = {k[len('runtime_output/'):]: v for k, v in manifest['recovery']['source_files'].items()
                      if k.startswith('runtime_output/')}
    for directory, files in ((source_run, manifest['recovery']['source_files']),
                             (run / 'workspace', manifest['input_files']),
                             (run / 'inputs', input_copies), (run / 'runtime_output', runtime_copies),
                             (run / 'decision_cache', manifest['recovery']['cache_files']),
                             (h.recorded_path(root, manifest['fds_directory']), manifest['fds_files'])):
        for name, digest in files.items():
            require(sha(h.inside(directory, name)) == digest, f'보존 원본·계산 스냅샷이 달라졌습니다: {name}')
    for path, digest in manifest['preserved_files'].items():
        require(sha(h.recorded_path(root, path)) == digest, f'보호·기존 결과가 달라졌습니다: {path}')


def verify_and_promote(root, run, h, stages, result=None):
    manifest, checkpoint = read(run / 'manifest.json'), read(run / 'checkpoint.json')
    require(sha(run / 'manifest.json') == checkpoint['manifest_sha256'], '체크포인트 manifest가 다릅니다.')
    unverified, final = run / 'results.unverified.json', run / 'results.json'
    artifact = unverified if unverified.exists() else final
    require(artifact.is_file() and sha(artifact) == checkpoint['artifact_sha256'], '완성 체크포인트 해시가 다릅니다.')
    stages.event('체크포인트 검증 시작')
    verify_preserved_files(root, run, h, manifest)
    if result is None:
        result = read(artifact)
    from persona_evac.integration.station import initialize_station, StationRequest
    from persona_evac.llm.private_decisions import validate_private
    from persona_evac.station_artifacts import station_signature, policy_matches
    source, config = read(run / 'inputs/persona_source.json'), read(run / 'inputs/scenario.json')
    initial = initialize_station(source, config, StationRequest.model_validate(manifest['settings']))['agents']
    require(station_signature() == manifest['implementation_sha256'] == result['implementation_sha256']
            == result['computation']['code_sha256'] and policy_matches(result), '계산 구현·정책 서명이 다릅니다.')
    require(result['summary'] == checkpoint['summary'] and result['summary']['count'] == len(result['agents']) == 200,
            '체크포인트 인원·집계가 다릅니다.')
    require(result['termination']['requested_duration_s'] == result['termination']['available_duration_s'] == 500
            and (result['summary']['all_evacuated'] or result['summary']['total_time_s'] == 500), '계산 시간이 다릅니다.')
    require(result['source']['artifact_sha256'] == manifest['source_sha256']
            and result['input_config_sha256'] == manifest['config_sha256'], '입력 출처가 다릅니다.')
    require([a['persona'] for a in result['agents']] == [a['persona'] for a in initial], '원본 인물이 달라졌습니다.')
    require(not [p for p in result['passages'] if p['stair_id'] == 'A_E' and p['entry'] >= 50], '차단 후 계단 진입이 있습니다.')
    require(not result['performance']['profile_inference_calls'] and not result['performance']['llm_call_count'],
            '복구 계산에 새 추론이 있습니다.')
    require(sha(run / 'cache_validation.json') == checkpoint['cache_validation_sha256']
            and read(run / 'cache_validation.json') == {'passed': True, 'hits': EXPECTED_COUNT,
                'unique_keys': EXPECTED_COUNT, 'new_inference_calls': 0, 'fallback_count': 0}, '캐시 검증 기록이 다릅니다.')
    decisions = result['decisions']
    expected = {Path(k).stem for k in manifest['recovery']['cache_files']
                if re.fullmatch(r'[0-9a-f]{64}\.json', Path(k).name)}
    require(len(decisions) == EXPECTED_COUNT and {d['cache_key'] for d in decisions} == expected
            and all(d['source'] == 'ollama_cache' for d in decisions), '정상 캐시 전체 재현 조건이 다릅니다.')
    for decision in decisions:
        meta = read(run / 'decision_cache' / h.CACHE_SUBDIR / (decision['cache_key'] + '.timing.json'))
        for key in ('input_sha256', 'subject_agent_id', 'subject_uuid', 'model_digest'):
            require(decision[key] == meta[key], f'개인 판단 근거가 다릅니다: {key}')
        checked = validate_private({str(decision['agent_id']): decision.get('raw_model_choice', decision['model_choice'])},
                                   [decision['observation']])[0]
        require(checked['priority'] == decision['priority'], '판단 전략 검증이 다릅니다.')
        if decision.get('execution_source') != 'stair_physical_constraint':
            require(checked['final_target'] == decision['final_target'], '판단 목표 검증이 다릅니다.')
    require(not final.exists() or sha(final) == checkpoint['artifact_sha256'], '다른 완료 결과가 이미 있습니다.')
    if unverified.exists():
        access(unverified).replace(access(final))
    report = {'status': '계산 완료·미적용', 'finished_at': stamp(), 'wall_s': checkpoint['wall_s'],
              'result_sha256': checkpoint['artifact_sha256'], 'summary': result['summary'],
              'termination': result['termination'], 'performance': result['performance'],
              'decision_sources': dict(Counter(d['source'] for d in decisions)), 'fallback_count': 0,
              'fallback_errors': {}, 'existing_results_preserved': True, 'fds_files_preserved': True,
              'stair_closure_validation_passed': True, 'prepared_profiles_preserved': True,
              'cache_validation': read(run / 'cache_validation.json'), 'checkpoint_promoted': True}
    save(run / 'report.json', report)
    checkpoint.update(status='검증 완료·승격', verified_at=report['finished_at'])
    save(run / 'checkpoint.json', checkpoint)
    stages.state.update(summary=result['summary'], simulation_time_s=result['summary']['total_time_s'],
                        finished_at=report['finished_at'])
    stages.event('계산 완료·미적용', artifact_sha256=report['result_sha256'])
    postprocess(root, run, result, stages)


def postprocess(root, run, result, stages):
    """완료 결과 객체를 재사용한다. 후속 오류는 완료 결과·보고서를 되돌리지 않는다."""
    status = {'result_completed': True, 'started_at': stamp(), 'same_result_object_used': True,
              'result_json_reloaded': False, 'steps': {}}
    manifest, report = read(run / 'manifest.json'), read(run / 'report.json')
    completed_hashes = {name: sha(run / name) for name in ('results.json', 'report.json', 'checkpoint.json')}
    original_path = list(sys.path)
    try:
        sys.path.insert(0, str(access(run / 'workspace/scripts')))
        for step in ('독립 감사', '화면용 재생 자료'):
            stages.event(step + ' 시작')
            try:
                for name, digest in manifest['postprocessing_files'].items():
                    require(sha(run / name) == digest, f'후속 처리 코드가 다릅니다: {name}')
                if step == '독립 감사':
                    destination = run / 'stair_fire_audit.json'
                    if destination.exists():
                        audit = read(destination)
                        require(audit['artifact_sha256'] == report['result_sha256'], '기존 감사 결과 해시가 다릅니다.')
                    else:
                        module = load_module(run / 'audit_entrypoint.py', 'preserved_stair_fire_audit')
                        audit = module.inspect(run, result=result)
                        save(destination, audit, overwrite=False)
                    status['steps'][step] = {'passed': audit['passed'],
                                             'checks_requiring_review': audit['checks_requiring_review']}
                else:
                    sys.path.insert(0, str(access(run / 'postprocessing')))
                    module = load_module(run / 'builder_entrypoint.py', 'preserved_local_replay_builder')
                    if (run / module.BUNDLE_NAME / 'manifest.json').is_file():
                        module.validate_bundle(run)
                    else:
                        module.build(root, run, result=result)
                        module.validate_bundle(run)
                    status['steps'][step] = {'passed': True, 'bundle': module.BUNDLE_NAME}
            except (Exception, RecoveryStopped) as exc:
                status['steps'][step] = {'passed': False, 'error': str(exc), 'traceback': traceback.format_exc()}
            finally:
                gc.collect()
            stages.event(step + ' 종료', **status['steps'][step])
            save(run / 'postprocessing.json', status)
    finally:
        sys.path[:] = original_path
        status['finished_at'] = stamp()
        status['completed_files_preserved'] = all(sha(run / name) == digest for name, digest in completed_hashes.items())
        save(run / 'postprocessing.json', status)
        stages.state['postprocessing'] = {name: value['passed'] for name, value in status['steps'].items()}
        stages.event('계산 완료·미적용', artifact_sha256=report['result_sha256'],
                     postprocessing=status['steps'], completed_files_preserved=status['completed_files_preserved'])


def writer_benchmark(directory, legacy=False):
    directory.mkdir(parents=True, exist_ok=False)
    # 약 48MiB 출력. 공유 객체 8192개 참조만 만들며 물리·모델 모듈은 읽지 않는다.
    block = {'문자': '가🙂abc' * 512, '수': [0.0, -0.0, 1e-300, 1e300]}
    data = {'shared': [block] * 8192}
    before = memory()
    started = time.perf_counter()
    if legacy:
        (directory / 'stream.json').write_text(json.dumps(data, ensure_ascii=False, indent=None), encoding='utf-8', newline='')
    else:
        save(directory / 'stream.json', data, indent=None, overwrite=False)
    report = {'passed': True, 'bytes': (directory / 'stream.json').stat().st_size,
              'sha256': sha(directory / 'stream.json'), 'before': before, 'after': memory(),
              'wall_s': time.perf_counter() - started, 'new_simulation': False, 'new_inference': False}
    report['writer'] = 'original_json_dumps' if legacy else 'buffered_json_dump'
    save(directory / 'report.json', report)
    print(json.dumps(report, ensure_ascii=False))


def preservation_self_test(directory):
    """작은 가상 실행 사본만 변조해 승격 전 보존 검사의 거부 동작을 검사한다."""
    root = directory / 'preservation_fixture'
    origin, source, run, fds = (root / name for name in ('origin', 'source', 'run', 'fds'))
    for folder in (origin, source, run, fds):
        folder.mkdir(parents=True)
    save(origin / 'manifest.json', {'fixture': True})
    (origin / 'run.py').write_bytes(b'# fixture runner\n')
    save(source / 'manifest.json', {'recovery': {'source_run': str(origin)}})
    (source / 'recovery.py').write_bytes(b'# fixture recovery\n')
    shutil.copy2(origin / 'run.py', source / 'source_run.py')
    shutil.copy2(origin / 'manifest.json', source / 'source_manifest.json')
    for name in ('workspace/example.py', 'inputs/source.json', 'runtime_output/config.json',
                 'decision_cache/key.json', 'decision_cache/key.timing.json'):
        path = source / name
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(b'{"fixture": true}\n')
        (run / name).parent.mkdir(exist_ok=True)
        shutil.copy2(path, run / name)
    for old, new in (('recovery.py', 'source_recovery.py'), ('manifest.json', 'source_manifest.json'),
                     ('source_run.py', 'source_run.py'), ('source_manifest.json', 'original_manifest.json')):
        shutil.copy2(source / old, run / new)
    (fds / 'fire.npz').write_bytes(b'fixture FDS')
    (root / 'preserved.json').write_bytes(b'fixture preserved result')
    (run / 'recovery_cached.py').write_bytes(b'# fixture cached runner\n')
    source_files = {p.relative_to(source).as_posix(): sha(p) for p in source.rglob('*') if p.is_file()}
    manifest = {'recovery': {'source_run': str(source), 'source_files': source_files,
        'entrypoint_sha256': sha(run / 'recovery_cached.py'),
        'source_entrypoint_sha256': sha(source / 'recovery.py'), 'source_manifest_sha256': sha(source / 'manifest.json'),
        'original_runner_sha256': sha(origin / 'run.py'), 'source_original_manifest_sha256': sha(origin / 'manifest.json'),
        'cache_files': {k[15:]: v for k, v in source_files.items() if k.startswith('decision_cache/')}},
        'input_files': {'example.py': sha(source / 'workspace/example.py')},
        'fds_directory': str(fds), 'fds_files': {'fire.npz': sha(fds / 'fire.npz')},
        'preserved_files': {str(root / 'preserved.json'): sha(root / 'preserved.json')}}

    class FixturePaths:
        @staticmethod
        def recorded_path(base, name):
            return (base / name).resolve()

        @staticmethod
        def inside(base, name):
            path = (base / name).resolve()
            require(path.is_relative_to(base), '검사 파일이 가상 실행 밖에 있습니다.')
            return path

    verify_preserved_files(root, run, FixturePaths, manifest)
    rejected = []
    for name in ('inputs/source.json', 'runtime_output/config.json', 'decision_cache/key.json',
                 'decision_cache/key.timing.json'):
        path, original = run / name, (run / name).read_bytes()
        path.write_bytes(original + b'changed')
        try:
            verify_preserved_files(root, run, FixturePaths, manifest)
        except RecoveryStopped:
            rejected.append(name)
        else:
            raise RecoveryStopped(f'변경된 사본을 거부하지 못했습니다: {name}')
        finally:
            path.write_bytes(original)
    verify_preserved_files(root, run, FixturePaths, manifest)
    require(all(sha(source / k) == v for k, v in source_files.items()), '가상 원본이 변경되었습니다.')
    project = Path(__file__).resolve().parents[1]
    retention = read(project / 'configs/result_retention.json')
    blocked_paths = []
    for entry in retention['protected_runs']:
        protected = (project / entry['path']).resolve()
        for candidate in (project / 'output/analysis' / entry['run_id'], protected, protected / 'new_fixture', protected.parent):
            before = candidate.exists()
            try:
                check_analysis_target(project, candidate)
            except RecoveryStopped:
                blocked_paths.append(str(candidate))
            else:
                raise RecoveryStopped('보호 검사 경로가 허용되었습니다.')
            require(candidate.exists() == before, '보호 경로의 존재 상태가 변경되었습니다.')
    return {'passed': True, 'changed_copies_rejected': rejected, 'protected_targets_rejected': blocked_paths,
            'fixture_originals_preserved': True, 'protected_paths_written': False}


def postprocessing_self_test(directory):
    checks = []
    for fail in (False, True):
        run = directory / ('postprocess_failure' if fail else 'postprocess_success')
        (run / 'workspace/scripts').mkdir(parents=True)
        (run / 'postprocessing').mkdir()
        result = {'marker': ['원본 결과🙂']}
        save(run / 'results.json', result)
        save(run / 'checkpoint.json', {'status': '검증 완료·승격'})
        save(run / 'report.json', {'status': '계산 완료·미적용', 'result_sha256': sha(run / 'results.json')})
        body = "raise ValueError('의도한 후속 검사 실패')" if fail else 'pass'
        audit_code = (f'def inspect(run, result=None):\n    assert id(result) == {id(result)}\n    {body}\n'
                      '    import hashlib\n    return {"passed": True, "checks_requiring_review": [], '
                      '"artifact_sha256": hashlib.sha256((run / "results.json").read_bytes()).hexdigest()}\n')
        builder_code = (f'BUNDLE_NAME = "local_replay"\ndef build(root, run, *, result=None):\n'
                        f'    assert id(result) == {id(result)}\n    {body}\n'
                        '    (run / BUNDLE_NAME).mkdir()\n    (run / BUNDLE_NAME / "manifest.json").write_text("{}")\n'
                        'def validate_bundle(run):\n    assert (run / BUNDLE_NAME / "manifest.json").is_file()\n')
        for name, code in (('audit_entrypoint.py', audit_code), ('builder_entrypoint.py', builder_code)):
            (run / name).write_text(code, encoding='utf-8')
        save(run / 'manifest.json', {'postprocessing_files': {name: sha(run / name)
             for name in ('audit_entrypoint.py', 'builder_entrypoint.py')}})
        stages = Stages(run, {'status': '계산 완료·미적용'})
        postprocess(directory, run, result, stages)
        status = read(run / 'postprocessing.json')
        require(status['completed_files_preserved'] and all(row['passed'] is not fail for row in status['steps'].values())
                and read(run / 'progress.json')['status'] == '계산 완료·미적용'
                and result == {'marker': ['원본 결과🙂']}, '후속 처리의 원본 보존·실패 분리가 다릅니다.')
        checks.append({'intentional_failure': fail, 'passed': True, 'same_object_used': True,
                       'completed_files_preserved': True})
    return checks


def self_test(directory):
    directory.mkdir(parents=True, exist_ok=False)
    fixture = {'한글': ['테스트🙂𐐷', {'x': 0.0, 'y': -0.0, 'tiny': 1e-300, 'large': 1e300}],
               'nested': {'empty': [], 'none': None, 'bool': True, 'quotes': '\"\\\n'}, 'shared': [1, 2, 3]}
    fixture['again'] = fixture['shared']
    checks = []
    for indent in (None, 2):
        expected = json.dumps(fixture, ensure_ascii=False, indent=indent).encode('utf-8')
        path = directory / ('compact.json' if indent is None else 'indented.json')
        save(path, fixture, indent=indent, overwrite=False)
        require(path.read_bytes() == expected and sha(path) == hashlib.sha256(expected).hexdigest(), '스트리밍 바이트가 다릅니다.')
        checks.append({'indent': indent, 'bytes': len(expected), 'sha256': sha(path)})
    command = [sys.executable, '-X', 'utf8', str(Path(__file__).resolve()), '--writer-benchmark', str(directory / 'bounded')]
    completed = subprocess.run(command, check=True, capture_output=True, text=True, encoding='utf-8')
    benchmark = read(directory / 'bounded/report.json')
    require(0 < benchmark['after'].get('peak_rss_bytes', 0) < 256 * 1024 * 1024,
            '소형 스트리밍 검사 RSS가 256MiB를 넘었습니다.')
    subprocess.run([sys.executable, '-X', 'utf8', str(Path(__file__).resolve()), '--writer-benchmark',
                    str(directory / 'legacy'), '--legacy-writer'], check=True, capture_output=True, text=True, encoding='utf-8')
    legacy = read(directory / 'legacy/report.json')
    require(legacy['bytes'] == benchmark['bytes'] and legacy['sha256'] == benchmark['sha256'], '공유 자료의 출력 바이트가 다릅니다.')
    report = {'passed': True, 'byte_equivalence': checks, 'bounded_writer': benchmark, 'original_writer': legacy,
              'preservation_negative_checks': preservation_self_test(directory),
              'postprocessing_checks': postprocessing_self_test(directory),
              'physics_executed': False, 'inference_executed': False}
    save(directory / 'report.json', report)
    print(json.dumps(report, ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source-run', type=Path)
    parser.add_argument('--output-dir', type=Path)
    parser.add_argument('--preflight', action='store_true')
    parser.add_argument('--finalize-only', type=Path)
    parser.add_argument('--self-test', type=Path)
    parser.add_argument('--writer-benchmark', type=Path, help=argparse.SUPPRESS)
    parser.add_argument('--legacy-writer', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    if args.self_test or args.writer_benchmark:
        directory = (args.self_test or args.writer_benchmark).resolve()
        check_analysis_target(root, directory)
        if args.self_test:
            self_test(directory)
        else:
            writer_benchmark(directory, args.legacy_writer)
        return
    if args.finalize_only:
        run = args.finalize_only.resolve()
        require(run.parent == root / 'output/simulation_runs' and (run / 'checkpoint.json').is_file(), '완성 체크포인트가 필요합니다.')
        protected = read(root / 'configs/result_retention.json')['protected_runs']
        require(run.name not in {p['run_id'] for p in protected}
                and all(not run.is_relative_to((root / p['path']).resolve())
                        and not (root / p['path']).resolve().is_relative_to(run) for p in protected),
                '보호 실행에서는 체크포인트 승격을 수행할 수 없습니다.')
        manifest = read(run / 'manifest.json')
        require(manifest['computation_mode'] == 'complete_cache_checkpoint', '이 복구 도구의 체크포인트가 아닙니다.')
        require(sha(run / 'source_recovery.py') == manifest['recovery']['source_entrypoint_sha256'], '보존 지원 코드가 다릅니다.')
        h = load_module(run / 'source_recovery.py', 'verified_finalize_support')
        source_run = h.recorded_path(root, manifest['recovery']['source_run']).resolve()
        require(not run.is_relative_to(source_run) and not source_run.is_relative_to(run),
                '원본 실행 경로에서는 체크포인트 승격을 수행할 수 없습니다.')
        configure_snapshot(run, h)
        stages = Stages(run, read(run / 'progress.json'))
        verify_and_promote(root, run, h, stages)
        return
    require(args.source_run is not None and (args.preflight or args.output_dir is not None), '원본 실행과 새 출력 경로가 필요합니다.')
    source_run = args.source_run.resolve()
    run = args.output_dir.resolve() if args.output_dir else None
    if run is not None:
        check_target(root, source_run, run)
    h, plan = preflight(root, source_run)
    if args.preflight:
        print(json.dumps({'passed': True, 'cache_count': len(plan['timings']), 'new_inference_allowed': False,
                          'files_written': False, 'source_environment': plan['source_environment'],
                          'source_files_checked': len(plan['source_files'])}, ensure_ascii=False))
        return
    run.mkdir(parents=True, exist_ok=False)
    runner = load_module(source_run / 'source_run.py', 'preserved_original_progress')
    state = {'status': '전체 캐시 복구 준비', 'started_at': stamp(), 'source_run': source_run.name}
    stages = Stages(run, state)
    save(run / 'progress.json', state)
    with access(run / 'run.log').open('w', encoding='utf-8') as log:
        output = runner.ProgressLog(sys.stdout, log, run, state)
        with redirect_stdout(output), redirect_stderr(output):
            try:
                execute(root, source_run, run, h, plan, stages)
            except BaseException as exc:
                status = '계산 완료·후속 처리 중단' if (run / 'report.json').is_file() else '복구 중단·완성 체크포인트 보존'
                stages.event(status, error=str(exc))
                raise


if __name__ == '__main__':
    main()
