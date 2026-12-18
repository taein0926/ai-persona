"""추가 인구의 준비 입력 선택. 기존 입력과 결과는 수정하지 않는다."""
from copy import deepcopy
import hashlib
import json
import math
from pathlib import Path


def file_hash(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def population_input_paths(source_path, config_path, count, population_id=None):
    source_path, config_path = Path(source_path), Path(config_path)
    base = json.loads(source_path.read_bytes())
    pop_dir = population_id or '200'
    directory = source_path.parent / 'populations' / pop_dir
    try:
        report_path = directory / 'preparation.json'
        report = json.loads(report_path.read_bytes()) if report_path.exists() else {}
        if population_id is None and count <= len(base['variants']['C']) and not report.get('use_for_all_counts'):
            return source_path, config_path
        if report['status'] != 'prepared_not_run' or not count <= report['count']:
            raise ValueError('요청 인원의 사전 준비가 완료되지 않았습니다.')
        if (report['base_source_sha256'] != file_hash(source_path)
                or report['base_config_sha256'] != file_hash(config_path)):
            raise ValueError('기존 입력이 변경되어 200명 사전 준비를 다시 검증해야 합니다.')
        if not {'persona_source.json', 'scenario.json'} <= set(report['prepared_files']):
            raise ValueError('200명 준비 파일의 필수 해시가 없습니다.')
        for name, expected in report['prepared_files'].items():
            relative = Path(name)
            if relative.is_absolute() or '..' in relative.parts:
                raise ValueError('사전 준비 파일 경로가 올바르지 않습니다.')
            if file_hash(directory / relative) != expected:
                raise ValueError(f'200명 사전 준비 파일의 해시가 다릅니다: {name}')
        return directory / 'persona_source.json', (config_path if population_id is None and count <= len(base['variants']['C'])
                                                   else directory / 'scenario.json')
    except (OSError, KeyError, TypeError) as exc:
        raise ValueError('200명 사전 입력이 없습니다. prepare_population_200.py를 실행하세요.') from exc


def extend_spawn_points(config, count=200):
    """기존 좌표를 앞에 유지하고 4:1 배치·1.2m 간격으로 좌표를 추가한다."""
    from shapely.geometry import LineString, Point
    from shapely.ops import unary_union
    from persona_evac.integration.station_connectors import compile_network
    from persona_evac.integration.station_layout import stair_path

    result = deepcopy(config)
    existing = result['spawn_points']
    if len(existing) >= count:
        return result
    if len(existing) % 5 or count % 5:
        raise ValueError('4:1 배치를 유지하려면 인원수가 5의 배수여야 합니다.')
    geometries = compile_network(config)['geometry']
    footprints = unary_union([
        LineString([p[:2] for p in stair_path(config, stair)]).buffer(stair['width_m']/2+.35, cap_style=2)
        for stair in config['stairs'] if config['nodes'][stair['from_node']]['floor'] == 'B2'
    ])
    chosen = {area: [(p['x'], p['y']) for p in existing if p['area'] == area] for area in ('A', 'B')}
    candidates = {}
    for area in chosen:
        safe = geometries[area].buffer(-.6).difference(footprints)
        x0, y0, x1, y1 = safe.bounds
        candidates[area] = [(x/2, y/2)
            for x in range(math.ceil(x0*2), math.floor(x1*2)+1)
            for y in range(math.ceil(y0*2), math.floor(y1*2)+1)
            if safe.covers(Point(x/2, y/2))
            and all(math.dist((x/2, y/2), p) >= 1.2 for p in chosen[area])]
    for index in range(len(existing), count):
        area = 'B' if index % 5 == 4 else 'A'
        if not candidates[area]:
            raise ValueError(f'{area}: 몸 간격을 유지할 시작 위치가 부족합니다.')
        point = max(candidates[area], key=lambda p: min(math.dist(p, q) for q in chosen[area]))
        chosen[area].append(point)
        candidates[area] = [p for p in candidates[area] if math.dist(p, point) >= 1.2]
        existing.append({'floor': 'B2', 'x': point[0], 'y': point[1], 'area': area})
    return result
