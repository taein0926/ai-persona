from __future__ import annotations

import gzip
import os
import json
import hashlib
import math
import re
import threading
from collections import OrderedDict
from copy import deepcopy
from uuid import uuid4
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, RedirectResponse, Response
from fastapi.middleware.gzip import GZipMiddleware

from persona_evac.integration.pyfds_adapter import inspect_pyfds_checkout
from persona_evac.integration.runner import run_experiment
from persona_evac.schemas import ExperimentResults
from persona_evac.station_artifacts import station_signature as _station_signature,policy_matches
from persona_evac.integration.station import StationRequest as StationRequest, simulate_station as simulate_station
from persona_evac.station_run_jobs import SavedRunRequest,create_run,launch_worker,run_path,find_saved_run


PACKAGE_ROOT = Path(__file__).resolve().parents[3]
ROOT = PACKAGE_ROOT if (PACKAGE_ROOT / "frontend/gaehwasan.html").exists() else Path.cwd()
OUTPUT = Path(os.environ.get("PERSONA_EVAC_OUTPUT", ROOT / "output"))
CONFIG = ROOT / "configs/experiments/mvp.json"
app = FastAPI(title="Persona Evacuation MVP", version="0.1.0")
app.add_middleware(GZipMiddleware,minimum_size=1024,compresslevel=3)
STATION_LOCK = threading.Lock()
_JSON_LOCK = threading.RLock()
_JSON_FILES = OrderedDict()
_VALIDATED_BUNDLES = OrderedDict()
SAVED_JOBS = {}


def _file_version(path):
    path=Path(path)
    try:
        stat=path.stat()
    except FileNotFoundError:
        return (str(path.resolve()),None)
    return (str(path.resolve()),stat.st_dev,stat.st_ino,stat.st_size,stat.st_mtime_ns,stat.st_ctime_ns)


def _read_json(path):
    """파일별 최신 해석 결과만 최대 4개 보관한다. 내부 반환값은 수정하지 않는다."""
    path=Path(path);name=str(path.resolve())
    with _JSON_LOCK:
        for _ in range(3):
            version=_file_version(path)
            cached=_JSON_FILES.get(name)
            if cached is not None and cached[0]==version:
                _JSON_FILES.move_to_end(name)
                return cached[1]
            value=json.loads(path.read_bytes())
            if version!=_file_version(path):continue
            _JSON_FILES[name]=(version,value);_JSON_FILES.move_to_end(name)
            while len(_JSON_FILES)>4:_JSON_FILES.popitem(last=False)
            return value
    raise HTTPException(status_code=503,detail='입력 파일이 갱신 중입니다. 잠시 후 다시 조회하세요.')


@app.middleware('http')
async def refresh_local_assets(request, call_next):
    response = await call_next(request)
    path = request.url.path
    if path == '/' or path.startswith('/api/') or path.endswith(('.js','.css')):
        response.headers['Cache-Control'] = 'no-store, max-age=0'
        response.headers['Pragma'] = 'no-cache'
        response.headers['Expires'] = '0'
    return response


def _results_path() -> Path:
    path = OUTPUT / "latest/results.json"
    if not path.exists():
        run_experiment(CONFIG)
    return path


def _station_source_path() -> Path:
    path = OUTPUT / "gaehwasan/persona_source.json"
    if not path.exists():
        raise HTTPException(status_code=422, detail="고유 페르소나 준비가 필요합니다: prepare-station-personas")
    source=_read_json(path)
    if source.get('provenance',{}).get('provider') not in (None,'ollama'):
        raise HTTPException(status_code=422,detail='로컬 Ollama로 페르소나 성향을 다시 준비해야 합니다.')
    return path


def _station_input_paths(agent_count):
    from persona_evac.persona.population_inputs import population_input_paths
    try:
        return population_input_paths(_station_source_path(), ROOT/'configs/scenarios/gaehwasan.json', agent_count)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _result_config_matches(result):
    count = result.get('summary', {}).get('count', len(result.get('agents', [])))
    try:
        config = (_station_input_paths(count)[1] if count > 100
                  else ROOT/'configs/scenarios/gaehwasan.json')
        return result.get('input_config_sha256') == hashlib.sha256(config.read_bytes()).hexdigest()
    except (OSError, HTTPException):
        return False


@app.get("/api/results")
def results() -> dict[str, object]:
    path = _results_path()
    try:
        payload = ExperimentResults.model_validate_json(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Invalid result artifact: {exc}") from exc
    data = payload.model_dump(mode="json")
    data["variants"] = {"C": data["variants"]["C"]}
    data["summaries"] = {"C": data["summaries"]["C"]}
    data["comparisons"] = []
    return data


@app.get("/api/health")
def health() -> dict[str, object]:
    return {"status": "ok", "pyfds": inspect_pyfds_checkout(ROOT / "vendor/pyFDS-Evac")}


@app.get("/")
def index(result: str | None = None):
    if result is None:
        try:
            preference=OUTPUT/'gaehwasan/display_selection.json'
            selected=_read_json(preference) if preference.exists() else {}
            run_id=selected.get('result_id','');follow=selected.get('follow_run_id','')
            query=''
            if re.fullmatch(r'[0-9]{8}T[0-9]{6}',follow):
                activation=OUTPUT/'gaehwasan/private_verification/activation.json'
                active=_read_json(activation) if activation.exists() else {}
                if active.get('run_id')==follow:run_id=follow
                else:query=f'&pending={follow}'
            if (re.fullmatch(r'[0-9]{8}T[0-9]{6}',run_id)
                    and (OUTPUT/'simulation_runs'/run_id/'results.json').is_file()):
                return RedirectResponse(f'/?result={run_id}{query}',status_code=307)
        except (OSError,ValueError,TypeError):
            pass
    return FileResponse(ROOT / "frontend/gaehwasan.html")


LOADED_SIGNATURE=_station_signature()


@app.get("/api/gaehwasan")
def gaehwasan_results() -> dict:
    artifact = OUTPUT / "gaehwasan/results.json"
    if not artifact.exists():
        raise HTTPException(status_code=404,detail={
            'code':'station_result_missing','message':'새 지도 기준 대피 계산 결과가 없습니다.'})
    result = _read_json(artifact)
    if (not _result_config_matches(result)
            or result.get('implementation_sha256') != _station_signature()
            or not policy_matches(result)):
        raise HTTPException(status_code=409,detail={
            'code':'station_result_outdated','message':'현재 지도·계산 코드와 맞지 않는 이전 결과는 표시하지 않습니다.'})
    # Only a matching computed artifact can enter the replay path.
    return {**result,'artifact_status':{'implementation_matches':True,
        'policy_matches':True,'automatic_recomputation':False}}


def _pick(value: dict, names: tuple[str, ...]) -> dict:
    return {name: value[name] for name in names if name in value}


_COMPACT_CACHE_SCHEMA = 'compact-v2'


def _round_num(value, digits: int = 3):
    if isinstance(value, bool) or not isinstance(value, float):
        return value
    rounded = round(value, digits)
    return 0.0 if rounded == 0 else rounded


def _round_point(point: dict, digits: int = 3) -> dict:
    out = {}
    if 'floor' in point:
        out['floor'] = point['floor']
    for key, value in point.items():
        if key != 'floor':
            out[key] = _round_num(value, digits)
    return out


def _simplify_motion_samples(samples: list, tol: float, dims: int) -> list:
    if len(samples) <= 2:
        return [[_round_num(v, 3 if i != 1 or dims != 1 else 4) for i, v in enumerate(row)] for row in samples]
    kept = []
    anchor = samples[0]
    candidate = samples[1]
    interior = []
    for point in samples[2:]:
        dt = point[0] - anchor[0]
        valid = dt > 0
        if valid:
            for row in interior + [candidate]:
                u = (row[0] - anchor[0]) / dt
                sq = 0.0
                for k in range(1, 1 + dims):
                    interp = anchor[k] + (point[k] - anchor[k]) * u
                    diff = interp - row[k]
                    sq += diff * diff
                if math.sqrt(sq) > tol:
                    valid = False
                    break
        if valid:
            interior.append(candidate)
            candidate = point
        else:
            kept.append(anchor)
            anchor = candidate
            candidate = point
            interior = []
    kept.append(anchor)
    kept.append(candidate)
    coord_digits = 4 if dims == 1 else 3
    return [[_round_num(row[0], 3), *(_round_num(v, coord_digits) for v in row[1:])] for row in kept]


def _compact_segment(segment: dict) -> dict:
    out = {
        'start': _round_num(segment['start'], 3),
        'end': _round_num(segment['end'], 3),
        'status': segment['status'],
        'from': _round_point(segment['from'], 3),
        'to': _round_point(segment['to'], 3),
    }
    if segment.get('stair_id') is not None:
        out['stair_id'] = segment['stair_id']
    if segment.get('stair_lane') is not None:
        out['stair_lane'] = segment['stair_lane']
    if segment.get('native_motion'):
        out['native_motion'] = _simplify_motion_samples(segment['native_motion'], 0.02, 3)
    if segment.get('stair_motion'):
        out['stair_motion'] = _simplify_motion_samples(segment['stair_motion'], 0.002, 1)
    return out


def _compress_segments(segments: list[dict], tol: float = 0.03) -> list[dict]:
    """연속된 등속 직선 이동 구간을 허용 오차(3cm) 내에서 병합한다."""
    if len(segments) <= 1:
        return [_compact_segment(s) for s in segments]
    merged = []
    cur = None
    interior = []
    for s in segments:
        if s.get('stair_motion') or s.get('native_motion') or s.get('stair_id') is not None or s.get('status') == 'on_stairs':
            if cur is not None:
                merged.append(cur)
                cur = None
                interior = []
            merged.append(_compact_segment(s))
            continue
        if cur is None:
            cur = _compact_segment(s)
            interior = []
            continue
        sf, st = s['from'], s['to']
        cf, ct = cur['from'], cur['to']
        can = (
            s['status'] == cur['status']
            and sf.get('floor') == ct.get('floor') == cf.get('floor') == st.get('floor')
            and abs(s['start'] - cur['end']) <= 1e-4
            and math.hypot(sf.get('x', 0.0) - ct.get('x', 0.0), sf.get('y', 0.0) - ct.get('y', 0.0)) <= 0.005
        )
        if can and s['status'] == 'walking':
            sp_prev = math.hypot(ct.get('x', 0.0) - cf.get('x', 0.0), ct.get('y', 0.0) - cf.get('y', 0.0)) / max(1e-3, cur['end'] - cur['start'])
            sp_new = math.hypot(st.get('x', 0.0) - sf.get('x', 0.0), st.get('y', 0.0) - sf.get('y', 0.0)) / max(1e-3, s['end'] - s['start'])
            if (sp_prev < 0.25) != (sp_new < 0.25):
                can = False
        if can:
            new_end = _round_num(s['end'], 3)
            new_to = _round_point(st, 3)
            total_dt = new_end - cur['start']
            if total_dt <= 0:
                can = False
            else:
                x0, y0 = cf.get('x', 0.0), cf.get('y', 0.0)
                nx, ny = new_to.get('x', 0.0), new_to.get('y', 0.0)
                for mt, mx, my in interior + [(cur['end'], ct.get('x', 0.0), ct.get('y', 0.0))]:
                    u = (mt - cur['start']) / total_dt
                    if math.hypot(x0 + (nx - x0) * u - mx, y0 + (ny - y0) * u - my) > tol:
                        can = False
                        break
        if can:
            interior.append((cur['end'], ct.get('x', 0.0), ct.get('y', 0.0)))
            cur['end'] = _round_num(s['end'], 3)
            cur['to'] = _round_point(st, 3)
        else:
            merged.append(cur)
            cur = _compact_segment(s)
            interior = []
    if cur is not None:
        merged.append(cur)
    return merged


def _compact_fire(fire: dict) -> dict:
    if not isinstance(fire, dict) or not fire.get('enabled'):
        return fire
    out = _pick(fire, ('enabled', 'notice', 'metadata', 'cells'))
    if 'frames' in fire:
        out['frames'] = [
            {
                'time_s': _round_num(frame['time_s'], 3),
                **({'k': [_round_num(v, 3) for v in frame['k']]} if 'k' in frame else {}),
                **({'temperature_c': [_round_num(v, 2) for v in frame['temperature_c']]} if 'temperature_c' in frame else {}),
            }
            for frame in fire['frames']
        ]
    if isinstance(fire.get('volume'), dict):
        vol = dict(fire['volume'])
        if 'frames' in vol:
            vol['frames'] = [
                {'time_s': _round_num(frame['time_s'], 3), 'k': [_round_num(v, 3) for v in frame['k']]}
                for frame in vol['frames']
            ]
        out['volume'] = vol
    return out


def _project_compact_replay(source: dict, artifact_status: dict) -> dict:
    """화면 재생에 필요한 항목만 추려 페이로드 크기와 브라우저 파싱 비용을 줄인다."""
    obs_fields = ('id', 'time_s', 'kind', 'landmark_id', 'to_floor', 'floor', 'perceived', 'area', 'polygons')
    agent_fields = (
        'agent_id', 'persona', 'mapping', 'pre_movement_s', 'desired_speed_mps', 'spawn',
        'evacuation_time_s', 'exit_id', 'fed', 'incapacitated_at_s',
        'visibility_blocked_history', 'experimental_profile', 'familiarity', 'initial_knowledge',
        'personal_knowledge', 'classification_pending', 'noncompletion_cause',
    )
    decision_fields = (
        'agent_id', 'time_s', 'priority', 'requested_movement', 'raw_model_choice',
        'executed_target', 'source', 'error', 'execution_source', 'decision_revision',
        'model_choice', 'final_target',
    )
    data = _pick(source, (
        'schema_version', 'scenario', 'backend', 'backend_notice', 'scenario_hash', 'summary',
        'replay_duration_s', 'agent_policy', 'movement_diagnostics', 'navigation_updates',
        'input_config_sha256', 'implementation_sha256', 'termination', 'computation', 'noncompletion',
        'performance',
    ))
    if 'fire' in source:
        data['fire'] = _compact_fire(source['fire'])
    data['behavior'] = _pick(source.get('behavior', {}), ('mode', 'model', 'provider', 'fallback_count'))
    data['agents'] = []
    for original in source.get('agents', []):
        agent = _pick(original, agent_fields)
        agent['segments'] = _compress_segments(original.get('segments', []))
        agent['initial_knowledge'] = {
            key: _pick(value, ('to_floor',))
            for key, value in original.get('initial_knowledge', {}).items()
        }
        agent['observations'] = [
            {**_pick(row, obs_fields), 'time_s': _round_num(row['time_s'], 3)}
            if 'time_s' in row else _pick(row, obs_fields)
            for row in original.get('observations', [])
            if row.get('kind') in {'landmark_seen', 'connection_learned', 'local_hazard', 'fire_area_seen'}
        ]
        agent['people_observations'] = [
            {'time_s': _round_num(row['time_s'], 3), 'floor': row['floor'], 'people_count': len(row['people'])}
            if 'floor' in row else {'time_s': _round_num(row['time_s'], 3), 'people_count': len(row['people'])}
            for row in original.get('people_observations', [])
        ]
        if 'gas_exposure_history' in original:
            agent['gas_exposure_history'] = [
                {
                    **row,
                    **({'time_s': _round_num(row['time_s'], 3)} if 'time_s' in row else {}),
                    **({'fed': _round_num(row['fed'], 4)} if 'fed' in row else {}),
                }
                for row in original['gas_exposure_history']
            ]
        data['agents'].append(agent)
    data['decisions'] = [_pick(row, decision_fields) for row in source.get('decisions', [])]
    if 'hazard_history' in source:
        data['hazard_history'] = [
            {
                **_pick(row, ('agent_id', 'time_s', 'floor', 'stair_id', 'extinction_per_m', 'fed')),
                **({'time_s': _round_num(row['time_s'], 3)} if 'time_s' in row else {}),
                **({'extinction_per_m': _round_num(row['extinction_per_m'], 3)} if 'extinction_per_m' in row else {}),
                **({'fed': _round_num(row['fed'], 4)} if 'fed' in row else {}),
            }
            for row in source.get('hazard_history', [])
        ]
    data['artifact_status'] = artifact_status
    return data


def _project_scene_preview(source: dict, artifact_status: dict) -> dict:
    """첫 화면용 역사 도면·요약·기본 인원 목록만 추려 즉시 렌더링한다."""
    agent_fields = (
        'agent_id', 'persona', 'mapping', 'pre_movement_s', 'desired_speed_mps', 'spawn',
        'experimental_profile', 'familiarity', 'classification_pending',
    )
    data = _pick(source, (
        'schema_version', 'scenario', 'backend', 'backend_notice', 'scenario_hash',
        'replay_duration_s', 'agent_policy', 'input_config_sha256', 'implementation_sha256',
        'termination', 'computation', 'noncompletion', 'performance',
    ))
    data['preview_summary'] = source.get('summary')
    data['behavior'] = _pick(source.get('behavior', {}), ('mode', 'model', 'provider', 'fallback_count'))
    fire = source.get('fire')
    data['fire'] = {'enabled': False, 'metadata': fire.get('metadata')} if isinstance(fire, dict) and fire.get('enabled') else {'enabled': False}
    data['agents'] = []
    for original in source.get('agents', []):
        agent = _pick(original, agent_fields)
        agent['initial_knowledge'] = {
            key: _pick(value, ('to_floor',))
            for key, value in original.get('initial_knowledge', {}).items()
        }
        agent['segments'] = []
        data['agents'].append(agent)
    data['decisions'] = []
    data['artifact_status'] = {**artifact_status, 'preview_only': True}
    return data


def _gaehwasan_config_path_for_result(result: dict) -> Path:
    count = result.get('summary', {}).get('count', len(result.get('agents', [])))
    return _station_input_paths(count)[1] if count > 100 else ROOT / 'configs/scenarios/gaehwasan.json'


def _read_small_json(path: Path) -> dict | None:
    try:
        return json.loads(path.read_bytes()) if path.is_file() else None
    except (OSError, ValueError):
        return None


def _write_atomic_bytes(path: Path, payload: bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f'.{uuid4().hex}.tmp')
    tmp.write_bytes(payload)
    tmp.replace(path)


def _cached_replay_meta(artifact: Path) -> dict | None:
    meta = _read_small_json(OUTPUT / 'runtime/replay_compact.meta.json')
    if not isinstance(meta, dict) or meta.get('schema') != _COMPACT_CACHE_SCHEMA:
        return None
    if meta.get('artifact_version') != list(_file_version(artifact)):
        return None
    if meta.get('code_signature') != _station_signature():
        return None
    config_path = meta.get('config_path')
    if not config_path or meta.get('config_version') != list(_file_version(Path(config_path))):
        return None
    activation = _read_small_json(OUTPUT / 'gaehwasan/private_verification/activation.json')
    status = meta.get('artifact_status', {})
    if (not isinstance(activation, dict)
            or activation.get('artifact_sha256') != status.get('artifact_sha256')
            or not meta.get('result_implementation_sha256')
            or activation.get('implementation_sha256') != meta.get('result_implementation_sha256')):
        return None
    return meta


def _verify_saved_replay_artifact():
    artifact = OUTPUT / 'gaehwasan/results.json'
    if not artifact.exists():
        raise HTTPException(status_code=404, detail={
            'code': 'station_result_missing', 'message': '재생할 저장 결과가 없습니다.'})
    version = _file_version(artifact)
    result = _read_json(artifact)
    activation_path = OUTPUT / 'gaehwasan/private_verification/activation.json'
    try:
        activation = _read_json(activation_path)
        with artifact.open('rb') as stream:
            digest = hashlib.file_digest(stream, 'sha256').hexdigest()
    except (OSError, ValueError):
        raise HTTPException(status_code=409, detail={
            'code': 'station_replay_unverified', 'message': '저장 결과의 활성화 검증 기록을 확인할 수 없습니다.'}) from None
    if version != _file_version(artifact):
        raise HTTPException(status_code=503, detail='저장 결과가 갱신 중입니다. 잠시 후 다시 조회하세요.')
    if (not isinstance(activation, dict) or not isinstance(result, dict)
            or activation.get('artifact_sha256') != digest
            or not result.get('implementation_sha256')
            or activation.get('implementation_sha256') != result['implementation_sha256']):
        raise HTTPException(status_code=409, detail={
            'code': 'station_replay_unverified', 'message': '저장 결과와 활성화 검증 기록이 일치하지 않습니다.'})
    scenario = result.get('scenario')
    agents = result.get('agents')
    summary = result.get('summary')
    if (not isinstance(scenario, dict) or not scenario.get('floors')
            or not isinstance(agents, list) or not agents
            or not isinstance(summary, dict) or summary.get('count') != len(agents)):
        raise HTTPException(status_code=422, detail={
            'code': 'station_replay_incomplete', 'message': '저장 결과에 재생할 지도·인원·결과가 없습니다.'})
    artifact_status = {
        'mode': 'stored_replay', 'snapshot_verified': True, 'artifact_sha256': digest,
        'implementation_matches': result['implementation_sha256'] == _station_signature(),
        'config_matches': _result_config_matches(result),
        'policy_matches': policy_matches(result), 'automatic_recomputation': False}
    return artifact, version, result, artifact_status


def _write_replay_meta(artifact: Path, version, result: dict, artifact_status: dict):
    try:
        config_path = _gaehwasan_config_path_for_result(result)
        meta = {
            'schema': _COMPACT_CACHE_SCHEMA,
            'artifact_version': list(version),
            'config_path': str(config_path),
            'config_version': list(_file_version(config_path)),
            'code_signature': _station_signature(),
            'result_implementation_sha256': result.get('implementation_sha256'),
            'artifact_status': artifact_status,
        }
        _write_atomic_bytes(
            OUTPUT / 'runtime/replay_compact.meta.json',
            json.dumps(meta, ensure_ascii=False).encode('utf-8'),
        )
    except (OSError, HTTPException):
        pass


@app.get('/api/gaehwasan/status')
def gaehwasan_status() -> dict:
    """초기 화면 로딩 시 404/409 네트워크 오류 없이 조회 가능한 모드를 반환한다."""
    artifact = OUTPUT / 'gaehwasan/results.json'
    if not artifact.exists():
        return {'mode': 'setup'}
    cached = _cached_replay_meta(artifact)
    if cached is not None:
        status = cached.get('artifact_status', {})
        if status.get('implementation_matches') and status.get('config_matches') and status.get('policy_matches'):
            return {'mode': 'current'}
        return {'mode': 'replay'}
    status_cache = _read_small_json(OUTPUT / 'runtime/station_status.meta.json')
    if isinstance(status_cache, dict) and status_cache.get('artifact_version') == list(_file_version(artifact)):
        try:
            config_ok = status_cache.get('config_version') == list(_file_version(Path(status_cache.get('config_path', ''))))
        except (OSError, TypeError):
            config_ok = False
        if config_ok and status_cache.get('code_signature') == _station_signature():
            if status_cache.get('is_current'):
                return {'mode': 'current'}
            activation = _read_small_json(OUTPUT / 'gaehwasan/private_verification/activation.json')
            if (isinstance(activation, dict)
                    and activation.get('artifact_sha256') == status_cache.get('artifact_sha256')
                    and status_cache.get('result_implementation_sha256')
                    and activation.get('implementation_sha256') == status_cache.get('result_implementation_sha256')):
                return {'mode': 'replay'}
            return {'mode': 'outdated'}
    try:
        version = _file_version(artifact)
        result = _read_json(artifact)
        is_current = bool(
            _result_config_matches(result)
            and result.get('implementation_sha256') == _station_signature()
            and policy_matches(result)
        )
        with artifact.open('rb') as stream:
            digest = hashlib.file_digest(stream, 'sha256').hexdigest()
        mode = 'current' if is_current else 'outdated'
        if not is_current:
            activation = _read_json(OUTPUT / 'gaehwasan/private_verification/activation.json')
            if (isinstance(activation, dict) and isinstance(result, dict)
                    and activation.get('artifact_sha256') == digest
                    and result.get('implementation_sha256')
                    and activation.get('implementation_sha256') == result['implementation_sha256']):
                mode = 'replay'
        try:
            cfg = _gaehwasan_config_path_for_result(result)
            _write_atomic_bytes(
                OUTPUT / 'runtime/station_status.meta.json',
                json.dumps({
                    'is_current': is_current,
                    'artifact_version': list(version),
                    'config_path': str(cfg),
                    'config_version': list(_file_version(cfg)),
                    'code_signature': _station_signature(),
                    'artifact_sha256': digest,
                    'result_implementation_sha256': result.get('implementation_sha256'),
                }, ensure_ascii=False).encode('utf-8'),
            )
        except (OSError, HTTPException):
            pass
        return {'mode': mode}
    except (OSError, ValueError):
        pass
    return {'mode': 'outdated'}


@app.get('/api/gaehwasan/scene')
def gaehwasan_saved_scene(request: Request = None):
    """저장된 시뮬레이션의 역사 도면·기본 정보만 우선 반환한다."""
    artifact = OUTPUT / 'gaehwasan/results.json'
    if not artifact.exists():
        raise HTTPException(status_code=404, detail={
            'code': 'station_result_missing', 'message': '재생할 저장 결과가 없습니다.'})
    accepts_gzip = 'gzip' in (request.headers.get('accept-encoding', '').lower() if request else '')
    scene_gz = OUTPUT / 'runtime/scene_compact.json.gz'
    if accepts_gzip and scene_gz.is_file() and _cached_replay_meta(artifact) is not None:
        return FileResponse(scene_gz, media_type='application/json',
                            headers={'Content-Encoding': 'gzip', 'Vary': 'Accept-Encoding'})
    artifact, version, result, artifact_status = _verify_saved_replay_artifact()
    projected = _project_scene_preview(result, artifact_status)
    if not accepts_gzip:
        return projected
    raw_bytes = json.dumps(projected, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode('utf-8')
    gz_bytes = gzip.compress(raw_bytes, compresslevel=6, mtime=0)
    try:
        _write_atomic_bytes(scene_gz, gz_bytes)
        _write_replay_meta(artifact, version, result, artifact_status)
    except OSError:
        pass
    return Response(content=gz_bytes, media_type='application/json',
                    headers={'Content-Encoding': 'gzip', 'Vary': 'Accept-Encoding'})


@app.get('/api/gaehwasan/replay')
def gaehwasan_saved_replay(request: Request = None, compact: bool = False):
    """활성화 당시 검증한 저장 결과만 읽는다. 현재 계산 조건으로 바꾸지 않는다."""
    artifact = OUTPUT / 'gaehwasan/results.json'
    if not artifact.exists():
        raise HTTPException(status_code=404, detail={
            'code': 'station_result_missing', 'message': '재생할 저장 결과가 없습니다.'})
    accepts_gzip = 'gzip' in (request.headers.get('accept-encoding', '').lower() if request else '')
    gz_path = OUTPUT / 'runtime/replay_compact.json.gz'
    if compact and accepts_gzip and gz_path.is_file() and _cached_replay_meta(artifact) is not None:
        return FileResponse(gz_path, media_type='application/json',
                            headers={'Content-Encoding': 'gzip', 'Vary': 'Accept-Encoding'})
    artifact, version, result, artifact_status = _verify_saved_replay_artifact()
    if not compact:
        return {**result, 'artifact_status': artifact_status}
    projected = _project_compact_replay(result, artifact_status)
    if not accepts_gzip:
        return projected
    raw_bytes = json.dumps(projected, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode('utf-8')
    gz_bytes = gzip.compress(raw_bytes, compresslevel=6, mtime=0)
    scene_raw = json.dumps(
        _project_scene_preview(result, artifact_status),
        ensure_ascii=False, separators=(',', ':'), allow_nan=False,
    ).encode('utf-8')
    try:
        _write_atomic_bytes(gz_path, gz_bytes)
        _write_atomic_bytes(OUTPUT / 'runtime/scene_compact.json.gz', gzip.compress(scene_raw, compresslevel=6, mtime=0))
        _write_replay_meta(artifact, version, result, artifact_status)
    except OSError:
        pass
    return Response(content=gz_bytes, media_type='application/json',
                    headers={'Content-Encoding': 'gzip', 'Vary': 'Accept-Encoding'})


@app.get('/api/gaehwasan/history/{run_id}')
def gaehwasan_history(run_id: str) -> dict:
    """지정한 저장 실행만 재생한다. 현재 활성 파일과 실행 중인 계산은 바꾸지 않는다."""
    if not re.fullmatch(r'[0-9]{8}T[0-9]{6}',run_id):
        raise HTTPException(status_code=404,detail='저장 실행을 찾을 수 없습니다.')
    directory=OUTPUT/'simulation_runs'/run_id;artifact=directory/'results.json';report_path=directory/'report.json'
    if (directory/'job.json').is_file() and not (directory/'local_replay/manifest.json').is_file():
        raise HTTPException(status_code=409,detail='계산 또는 재생 자료 생성 중입니다. 진행 화면에서 완료를 기다려 주세요.')
    if not artifact.is_file() or not report_path.is_file():
        raise HTTPException(status_code=404,detail='완료된 저장 결과가 없습니다.')
    if (directory/'local_replay').exists():
        from scripts.build_saved_run_replay import validate_bundle,small_json
        bundle_dir = directory / 'local_replay'
        audit_path = directory / 'stair_fire_audit.json'
        bundle_paths = (
            artifact,
            report_path,
            bundle_dir / 'manifest.json',
            bundle_dir / 'replay.json.gz',
            audit_path,
        )
        cacheable = not any(p.is_symlink() for p in bundle_paths)
        bundle_key = tuple(_file_version(p) for p in bundle_paths) if cacheable else None
        if cacheable:
            with _JSON_LOCK:
                cached_bundle = _VALIDATED_BUNDLES.get(bundle_key)
                if cached_bundle is not None:
                    _VALIDATED_BUNDLES.move_to_end(bundle_key)
                    compressed, cached_headers = cached_bundle
                    if compressed.is_file():
                        return FileResponse(compressed, media_type='application/json', headers=dict(cached_headers))
        try:
            compressed = validate_bundle(directory)
            headers={'Content-Encoding':'gzip','Vary':'Accept-Encoding'}
            if audit_path.is_file():
                audit=small_json(audit_path);completed=small_json(report_path)
                manifest=small_json(directory/'local_replay/manifest.json')
                if (audit.get('passed') is False and audit.get('artifact_sha256')
                        ==completed.get('result_sha256')==manifest.get('source_result_sha256')):
                    headers['X-Simulation-Audit']='review'
                    if '시설 입구 장기 정체' in audit.get('checks_requiring_review',[]):
                        headers['X-Simulation-Audit-Reason']='movement_stall'
            if cacheable and tuple(_file_version(p) for p in bundle_paths) == bundle_key:
                with _JSON_LOCK:
                    _VALIDATED_BUNDLES[bundle_key] = (compressed, dict(headers))
                    _VALIDATED_BUNDLES.move_to_end(bundle_key)
                    while len(_VALIDATED_BUNDLES) > 8:
                        _VALIDATED_BUNDLES.popitem(last=False)
        except (OSError,ValueError,TypeError,KeyError,EOFError) as exc:
            raise HTTPException(status_code=409,detail='저장 재생 자료 검증 실패: '+str(exc)) from exc
        return FileResponse(compressed,media_type='application/json',headers=headers)
    version=_file_version(artifact)
    result=_read_json(artifact);report=_read_json(report_path)
    with artifact.open('rb') as stream:digest=hashlib.file_digest(stream,'sha256').hexdigest()
    if version!=_file_version(artifact):
        raise HTTPException(status_code=503,detail='저장 결과가 갱신 중입니다.')
    if digest!=report.get('result_sha256') or result.get('summary')!=report.get('summary'):
        raise HTTPException(status_code=409,detail='저장 결과와 완료 기록이 일치하지 않습니다.')
    return {**result,'artifact_status':{
        'mode':'stored_replay','snapshot_verified':True,'artifact_sha256':digest,'history_run_id':run_id,
        'implementation_matches':result.get('implementation_sha256')==_station_signature(),
        'config_matches':_result_config_matches(result),
        'policy_matches':policy_matches(result),'automatic_recomputation':False}}


@app.get('/api/gaehwasan/activation')
def gaehwasan_activation() -> dict:
    """현재 화면에 연결한 별도 계산의 반영 정보만 읽는다. 계산을 시작하지 않는다."""
    pending=OUTPUT/'gaehwasan/pending_run.json'
    activation=OUTPUT/'gaehwasan/private_verification/activation.json'
    try:run=_read_json(pending) if pending.exists() else None
    except (OSError,ValueError):run=None
    try:active=_read_json(activation) if activation.exists() else {}
    except (OSError,ValueError):active={}
    return {'run':run,'active_artifact_sha256':active.get('artifact_sha256')}


@app.get('/api/gaehwasan/setup')
def gaehwasan_setup(agent_count: Annotated[int,Query(ge=10,le=200)] = 100) -> dict:
    """Return real simulation inputs, without constructing a result or advancing time."""
    from persona_evac.integration.station import initialize_station
    from persona_evac.integration.station_layout import attach_display_geometry
    from persona_evac.integration.fds_environment import geometry_hash,sha

    source_path, config_path = _station_input_paths(agent_count)
    config = _read_json(config_path)
    source = _read_json(source_path)
    setup = initialize_station(source,config,StationRequest(agent_count=agent_count),preview_only=True)
    _attach_prepared_profiles(setup,source,source_path)
    attach_display_geometry(setup['scenario'])
    setup['calculation_available'] = config.get('simulation_enabled') is not False
    meta_path = OUTPUT/'fds/gaehwasan/derived/metadata.json'
    if meta_path.exists():
        meta = _read_json(meta_path)
        if (meta.get('geometry_sha256') == geometry_hash(config)
                and meta.get('deck_sha256') == sha(ROOT/'configs/fds/gaehwasan.fds')
                and (meta_path.parent/'fields.npz').exists()):
            setup['fire_precomputation'] = {'status':'ready','duration_s':meta['time_end_s'],
                'mesh_cell_m':meta['mesh_cell_m'],
                'gas_exposure_ready':all(key in meta.get('quantities',{}) for key in ('co','co2','o2'))}
    return setup


def _attach_prepared_profiles(setup,source,source_path):
    """원본·정책·모델이 일치하는 준비 성향만 읽는다. 조회 중 추론하지 않는다."""
    from persona_evac.agent_policy import POLICY
    from persona_evac.llm.ollama import DEFAULT_MODEL
    from persona_evac.persona.full_profile import CONFIG,ProfileFormatError,validate_full_profile

    path=source_path.parent/'profile_preparations/full_persona'/CONFIG['version']/'profiles.json'
    try:
        prepared=_read_json(path)
        if (prepared.get('classification_method')!='full_persona'
                or prepared.get('version')!=CONFIG['version']
                or prepared.get('source_sha256')!=hashlib.sha256(source_path.read_bytes()).hexdigest()):
            return
        provenance=source['provenance']
        model={'name':provenance.get('model'),
               'digest':provenance.get('mapping_settings',{}).get('model_digest')}
        if model['name']!=os.environ.get('OLLAMA_MODEL',DEFAULT_MODEL) or not model['digest']:
            return
        rows=prepared['profiles'];profiles={row['agent_id']:row['profile'] for row in rows}
        if len(profiles)!=len(rows):return
        selected=[]
        for agent in setup['agents']:
            if agent.get('classification_pending'):return
            profile=profiles[agent['source_agent_id']]
            validate_full_profile(profile,agent['persona'],POLICY['experiment_seed'])
            if profile['model']!=model:return
            selected.append((agent,profile))
    except (OSError,ValueError,KeyError,TypeError,ProfileFormatError):
        return
    for agent,profile in selected:
        agent['experimental_profile']=deepcopy(profile)


@app.post("/api/gaehwasan")
def gaehwasan_run(request: StationRequest) -> dict:
    if _station_signature()!=LOADED_SIGNATURE:
        raise HTTPException(status_code=409,detail='계산 코드가 변경되었습니다. 앱을 재시작한 뒤 계산하세요.')
    if not STATION_LOCK.acquire(blocking=False):
        raise HTTPException(status_code=409, detail="다른 대피 계산이 진행 중입니다.")
    try:
        source_path, config_path = _station_input_paths(request.agent_count)
        source_text = source_path.read_bytes()
        config = json.loads(config_path.read_text(encoding="utf-8"))
        if config.get('simulation_enabled') is False:
            raise HTTPException(status_code=409,detail='시뮬레이션 계산은 보류 중입니다. 명시적으로 계산을 재개한 뒤 실행할 수 있습니다.')
        try:
            result = simulate_station(json.loads(source_text),config,request)
        except (ValueError,RuntimeError) as exc:
            raise HTTPException(status_code=422,detail=str(exc)) from exc
        result["source"]["artifact_sha256"] = hashlib.sha256(source_text).hexdigest()
        result["input_config_sha256"] = hashlib.sha256(config_path.read_bytes()).hexdigest()
        result["implementation_sha256"] = _station_signature()
        if result['implementation_sha256']!=LOADED_SIGNATURE:
            raise HTTPException(status_code=409,detail='계산 도중 코드가 변경되어 결과를 저장하지 않았습니다.')
        result['computation']={'code_sha256':LOADED_SIGNATURE,'kind':'recomputed_by_api'}
        path = OUTPUT / "gaehwasan/results.json"
        path.parent.mkdir(parents=True,exist_ok=True)
        temp=path.with_suffix(f".{uuid4().hex}.tmp")
        temp.write_text(json.dumps(result,ensure_ascii=False),encoding="utf-8")
        temp.replace(path)
        return result
    finally:
        STATION_LOCK.release()


@app.post('/api/gaehwasan/runs',status_code=202)
def start_saved_station_run(request:SavedRunRequest):
    existing=find_saved_run(OUTPUT,request)
    if existing is not None:
        return {'run_id':existing.name,'state':'completed','reused':True,
                'replay_url':f'/api/gaehwasan/history/{existing.name}','result_url':f'/?result={existing.name}'}
    if STATION_LOCK.locked():raise HTTPException(status_code=409,detail='다른 대피 계산이 진행 중입니다.')
    try:
        run=create_run(ROOT,OUTPUT,request)
        try:SAVED_JOBS[run.name]=launch_worker(run)
        except Exception as exc:
            from persona_evac.station_run_jobs import write,stamp
            write(run/'progress.json',{'state':'failed','status':'실행 시작 실패','run_id':run.name,'error':str(exc),'finished_at':stamp()})
            raise
        return {'run_id':run.name,'state':'queued','status_url':f'/api/gaehwasan/runs/{run.name}',
                'result_url':f'/?result={run.name}'}
    except (ValueError,OSError,KeyError) as exc:
        raise HTTPException(status_code=422,detail=str(exc)) from exc


@app.get('/api/gaehwasan/runs/{run_id}')
def saved_station_run_status(run_id:str):
    try:run=run_path(OUTPUT,run_id)
    except ValueError as exc:raise HTTPException(status_code=422,detail=str(exc)) from exc
    if not (run/'job.json').is_file() or not (run/'progress.json').is_file():
        raise HTTPException(status_code=404,detail='해당 계산 실행을 찾을 수 없습니다.')
    progress=deepcopy(_read_json(run/'progress.json'))
    process=SAVED_JOBS.get(run_id)
    if process is not None and process.poll() is not None and progress.get('state') not in ('completed','failed'):
        progress.update(state='failed',status='계산 프로세스 중단',error=f'종료 코드 {process.returncode}. 실행 폴더의 worker.log를 확인해 주세요.')
    elif process is None and progress.get('worker_pid') and progress.get('state') not in ('completed','failed'):
        try:
            pid=progress['worker_pid'];os.kill(pid,0)
            command=Path(f'/proc/{pid}/cmdline')
            if command.exists() and str(run).encode() not in command.read_bytes():raise ProcessLookupError()
        except (OSError,TypeError):
            progress.update(state='failed',status='계산 프로세스 중단',error='계산 프로세스가 종료됐습니다. 실행 폴더의 worker.log를 확인해 주세요.')
    return progress


@app.get("/{asset_name}")
def asset(asset_name: str) -> FileResponse:
    if asset_name not in {"station_viewer.js", "private_inspector.js", "station_base.css", "gaehwasan.js", "gaehwasan.css", "gaehwasan3d.js"}:
        raise HTTPException(status_code=404)
    return FileResponse(ROOT / "frontend" / asset_name)


@app.get('/vendor/three/{asset}')
def three_asset(asset:str):
    if asset not in {'three.module.js','three.core.js','OrbitControls.js','LICENSE'}:
        raise HTTPException(status_code=404)
    return FileResponse(ROOT/'vendor/three'/asset)
