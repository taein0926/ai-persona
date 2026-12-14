"""완료된 로컬 실행의 원본을 보존하며 화면용 압축 자료만 별도로 만든다."""
from __future__ import annotations

import argparse
from decimal import Decimal
import gc
import gzip
import hashlib
import json
import math
from pathlib import Path
import re
import sys
import zlib

try:
    from .build_pages import pick, project_replay
except ImportError:
    from build_pages import pick, project_replay


MAX_PAYLOAD_BYTES = 512 * 1024 * 1024
BUNDLE_NAME = 'local_replay'
KIND = 'local_saved_run_replay_v1'
PROTECTED_IDS = {'20261103T120134'}
PRESERVED_TOP_FIELDS = {
    'schema_version', 'scenario', 'backend', 'backend_notice', 'scenario_hash', 'summary',
    'replay_duration_s', 'fire', 'agent_policy', 'movement_diagnostics', 'navigation_updates',
    'input_config_sha256', 'implementation_sha256', 'source', 'computation', 'termination',
    'noncompletion', 'performance',
}


def file_sha(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def file_version(path):
    stat = Path(path).stat()
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def small_json(path):
    if Path(path).stat().st_size > 4 * 1024 * 1024:
        raise ValueError('검증 기록의 크기가 허용 범위를 넘습니다.')
    with Path(path).open(encoding='utf-8') as stream:
        result = json.load(stream)
    if not isinstance(result, dict):
        raise ValueError('검증 기록은 JSON 객체여야 합니다.')
    return result


def require_completed(report):
    summary, termination = report.get('summary', {}), report.get('termination', {})
    if not str(report.get('status', '')).startswith('계산 완료') or not report.get('finished_at'):
        raise ValueError('완료 기록이 있는 실행만 재생 자료로 만들 수 있습니다.')
    count = summary.get('count')
    requested, available = termination.get('requested_duration_s'), termination.get('available_duration_s')
    duration = summary.get('total_time_s')
    values = (requested, available, duration)
    if (type(count) is not int or count < 1 or any(type(v) not in (int, float)
            or not math.isfinite(v) or v <= 0 for v in values)
            or available < requested or duration > requested + 1e-6
            or termination.get('reason') not in ('all_evacuated', 'time_limit')
            or (termination['reason'] == 'time_limit' and abs(duration-requested) > 1e-6)
            or (termination['reason'] == 'all_evacuated' and not summary.get('all_evacuated'))):
        raise ValueError('완료 기록의 인원·계산 범위·종료 사유가 일치하지 않습니다.')
    if not re.fullmatch(r'[0-9a-f]{64}', report.get('result_sha256', '')):
        raise ValueError('완료 기록에 원본 결과 해시가 없습니다.')


def project_local_replay(source, run_id, source_sha256):
    data = project_replay(source)
    data.update(pick(source, ('source', 'computation', 'termination', 'noncompletion', 'performance')))
    data['behavior'].update(pick(source.get('behavior', {}), ('provider', 'fallback_count')))
    for original, projected in zip(source['agents'], data['agents']):
        projected.update(pick(original, ('classification_pending', 'noncompletion_cause')))
    for original, projected in zip(source.get('decisions', []), data['decisions']):
        projected.update(pick(original, ('source', 'error', 'execution_source', 'decision_revision',
                                        'model_choice', 'final_target')))
    data['calculation_available'] = False
    data['artifact_status'] = {'mode': 'stored_replay', 'snapshot_verified': True,
        'artifact_sha256': source_sha256, 'history_run_id': run_id,
        'automatic_recomputation': False, 'projection': KIND}
    return data


def _json_number(value):
    # json.load와 동일한 binary64 변환. 큰 정수는 int 그대로 유지한다.
    return float(value) if isinstance(value, Decimal) else value


def _normal_numbers(value):
    if isinstance(value, dict):
        for key in value:
            value[key] = _normal_numbers(value[key])
    elif isinstance(value, list):
        for index in range(len(value)):
            value[index] = _normal_numbers(value[index])
    else:
        value = _json_number(value)
    return value


def _read_value(first, events):
    """ijson이 해석한 단일 항목만 구성한다. 전체 최상위 배열은 구성하지 않는다."""
    from ijson.common import ObjectBuilder
    builder = ObjectBuilder()
    _, event, value = first
    builder.event(event, value)
    depth = int(event in ('start_map', 'start_array'))
    while depth:
        _, event, value = next(events)
        builder.event(event, value)
        depth += int(event in ('start_map', 'start_array')) - int(event in ('end_map', 'end_array'))
    return _normal_numbers(builder.value)


def _skip_value(first, events):
    depth = int(first[1] in ('start_map', 'start_array'))
    while depth:
        event = next(events)[1]
        depth += int(event in ('start_map', 'start_array')) - int(event in ('end_map', 'end_array'))


def _dump(value, writer):
    # 호출 단위는 대피자 한 명 또는 더 작은 항목이다. 토큰마다 압축 버퍼를
    # 호출하지 않도록 이 작은 단위만 직렬화하고 원본 전체는 적재하지 않는다.
    writer.write(json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False))


def _copy_value(first, events, writer):
    """이미 파싱된 토큰을 그대로 직렬화한다. 큰 화재·진단 배열도 적재하지 않는다."""
    event, value = first[1:]
    if event not in ('start_map', 'start_array'):
        _dump(_json_number(value), writer)
        return bool(value)
    mapping = event == 'start_map'
    writer.write('{' if mapping else '[')
    count = 0
    while True:
        item = next(events)
        if item[1] == ('end_map' if mapping else 'end_array'):
            break
        if count:
            writer.write(',')
        if mapping:
            if item[1] != 'map_key':
                raise ValueError('JSON 객체의 항목 경계가 올바르지 않습니다.')
            _dump(item[2], writer)
            writer.write(':')
            item = next(events)
        _copy_value(item, events, writer)
        count += 1
    writer.write('}' if mapping else ']')
    return count > 0


def stream_project(stream, writer, run_id, source_sha256, report):
    """원본을 한 번 파싱하며 기존 project_local_replay와 같은 값을 출력한다."""
    try:
        import ijson
    except ImportError as exc:
        raise RuntimeError('스트리밍 재생 변환에는 ijson이 필요합니다.') from exc
    events = iter(ijson.parse(stream, use_float=False))
    if next(events, None) != ('', 'start_map', None):
        raise ValueError('원본 결과는 JSON 객체여야 합니다.')
    seen, emitted, validation = set(), set(), {}
    agent_count = 0
    writer.write('{')

    def start_field(key):
        if emitted:
            writer.write(',')
        _dump(key, writer)
        writer.write(':')
        emitted.add(key)

    for prefix, event, key in events:
        if (prefix, event) == ('', 'end_map'):
            break
        if prefix or event != 'map_key' or key in seen:
            raise ValueError('원본 최상위 필드가 중복되었거나 올바르지 않습니다.')
        seen.add(key)
        first = next(events)
        if key in ('agents', 'decisions', 'hazard_history'):
            if first[1] != 'start_array':
                raise ValueError('원본 인원·판단·화재 표본은 배열이어야 합니다.')
            start_field(key)
            writer.write('[')
            count = 0
            while True:
                item = next(events)
                if item[1] == 'end_array':
                    break
                original = _read_value(item, events)
                if key == 'agents':
                    projected = project_local_replay({'agents': [original]}, run_id, source_sha256)['agents'][0]
                    agent_count += 1
                elif key == 'decisions':
                    projected = project_local_replay({'agents': [], 'decisions': [original]}, run_id, source_sha256)['decisions'][0]
                else:
                    projected = pick(original, ('agent_id', 'time_s', 'floor', 'stair_id', 'extinction_per_m'))
                if count:
                    writer.write(',')
                _dump(projected, writer)
                count += 1
                del original, projected
            writer.write(']')
        elif key == 'behavior':
            if first[1] != 'start_map':
                raise ValueError('원본 판단 설정은 JSON 객체여야 합니다.')
            behavior = {}
            while True:
                item = next(events)
                if item[1] == 'end_map':
                    break
                name = item[2]
                value = next(events)
                if name in ('mode', 'model', 'provider', 'fallback_count'):
                    behavior[name] = _read_value(value, events)
                else:
                    _skip_value(value, events)
            start_field(key)
            _dump(behavior, writer)
        elif key in PRESERVED_TOP_FIELDS:
            start_field(key)
            if key in ('summary', 'termination', 'scenario', 'implementation_sha256'):
                value = _read_value(first, events)
                validation[key] = bool(value.get('floors')) if key == 'scenario' else value
                _dump(value, writer)
                del value
            else:
                nonempty = _copy_value(first, events, writer)
                if key == 'fire':
                    validation['fire'] = nonempty
        else:
            _skip_value(first, events)
    else:
        raise ValueError('원본 JSON 객체가 끝나지 않았습니다.')
    if next(events, None) is not None:
        raise ValueError('원본 JSON 뒤에 추가 자료가 있습니다.')
    if (validation.get('summary') != report['summary'] or validation.get('termination') != report['termination']
            or agent_count != report['summary']['count'] or not validation.get('scenario')
            or not validation.get('fire') or not validation.get('implementation_sha256')):
        raise ValueError('원본 결과의 인원·지도·화재·완료 기록이 일치하지 않습니다.')
    for key, default in (('behavior', {}), ('decisions', []), ('hazard_history', [])):
        if key not in emitted:
            start_field(key)
            _dump(default, writer)
    additions = project_local_replay({'agents': []}, run_id, source_sha256)
    for key in ('calculation_available', 'artifact_status'):
        start_field(key)
        _dump(additions[key], writer)
    writer.write('}\n')
    return validation['implementation_sha256']


class PayloadWriter:
    """문자열 조각을 바로 압축하며 해제 후 크기와 해시를 계산한다."""
    def __init__(self, compressed, limit):
        self.compressed, self.limit = compressed, limit
        self.size, self.digest = 0, hashlib.sha256()
        self.buffer = bytearray()

    def write(self, text):
        raw = text.encode('utf-8')
        self.size += len(raw)
        if self.size > self.limit:
            raise ValueError('재생 자료가 로컬 해제 크기 상한을 넘었습니다.')
        self.digest.update(raw)
        self.buffer.extend(raw)
        if len(self.buffer) >= 1024 * 1024:
            self.flush()
        return len(text)

    def flush(self):
        if self.buffer:
            self.compressed.write(self.buffer)
            self.buffer.clear()


def build(root, run, *, result=None, streaming=False, max_payload_bytes=MAX_PAYLOAD_BYTES):
    """result가 있으면 호출자가 방금 저장한 동일 객체를 읽기 전용으로 사용한다."""
    root, run = Path(root).resolve(), Path(run).resolve()
    if run.parent != root / 'output/simulation_runs' or not re.fullmatch(r'\d{8}T\d{6}', run.name):
        raise ValueError('프로젝트 안의 저장 실행 폴더를 지정해 주세요.')
    protected = PROTECTED_IDS | {row['run_id'] for row in small_json(root / 'configs/result_retention.json')['protected_runs']}
    if run.name in protected:
        raise ValueError('영구 보존 실행에는 재생 자료를 쓰지 않습니다.')
    destination = run / BUNDLE_NAME
    if destination.exists():
        raise ValueError('재생 자료 폴더가 이미 있습니다. 덮어쓰지 않습니다.')
    artifact, report_path = run / 'results.json', run / 'report.json'
    versions = {p: file_version(p) for p in (artifact, report_path)}
    report = small_json(report_path)
    require_completed(report)
    source_sha256, report_sha256 = file_sha(artifact), file_sha(report_path)
    if source_sha256 != report['result_sha256']:
        raise ValueError('원본 결과와 완료 기록의 해시가 다릅니다.')
    if streaming and result is not None:
        raise ValueError('원본 파일 스트리밍과 메모리 결과는 동시에 지정할 수 없습니다.')
    projection = None
    if streaming:
        try:
            import ijson  # noqa: F401
        except ImportError as exc:
            raise RuntimeError('스트리밍 재생 변환에는 ijson이 필요합니다.') from exc
    elif result is None:
        with artifact.open(encoding='utf-8') as stream:
            source = json.load(stream)
    else:
        source = result
    if not streaming:
        if (source.get('summary') != report['summary'] or source.get('termination') != report['termination']
                or len(source.get('agents', [])) != report['summary']['count']
                or not source.get('scenario', {}).get('floors') or not source.get('fire')
                or not source.get('implementation_sha256')):
            raise ValueError('원본 결과의 인원·지도·화재·완료 기록이 일치하지 않습니다.')
        projection = project_local_replay(source, run.name, source_sha256)
        del source
    gc.collect()
    if any(file_version(p) != version for p, version in versions.items()):
        raise ValueError('재생 자료 생성 중 원본 결과가 변경되었습니다.')
    destination.mkdir(exist_ok=False)
    compressed_path = destination / 'replay.json.gz'
    temporary = destination / 'replay.json.gz.partial'
    with temporary.open('xb', buffering=1024 * 1024) as raw:
        with gzip.GzipFile(filename='', mode='wb', fileobj=raw, compresslevel=6, mtime=0) as compressed:
            writer = PayloadWriter(compressed, min(max_payload_bytes, MAX_PAYLOAD_BYTES))
            if streaming:
                with artifact.open('rb', buffering=1024 * 1024) as stream:
                    implementation_sha256 = stream_project(stream, writer, run.name, source_sha256, report)
            else:
                json.dump(projection, writer, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
                writer.write('\n')
                implementation_sha256 = projection['implementation_sha256']
            writer.flush()
    manifest = {'version': 1, 'kind': KIND, 'file': compressed_path.name,
        'source_result_sha256': source_sha256, 'source_result_bytes': artifact.stat().st_size,
        'source_report_sha256': report_sha256, 'summary': report['summary'], 'termination': report['termination'],
        'source_implementation_sha256': implementation_sha256,
        'payload_bytes': writer.size, 'payload_sha256': writer.digest.hexdigest(),
        'compressed_bytes': temporary.stat().st_size, 'compressed_sha256': file_sha(temporary),
        'notice': '로컬 저장 실행의 표시 전용 자료입니다. 원본 결과는 별도로 완전 보존합니다.'}
    del projection
    gc.collect()
    if (any(file_version(p) != version for p, version in versions.items())
            or file_sha(artifact) != source_sha256 or file_sha(report_path) != report_sha256):
        raise ValueError('재생 자료 생성 중 원본 결과 또는 완료 기록이 변경되었습니다.')
    temporary.rename(compressed_path)
    manifest_tmp = destination / 'manifest.json.partial'
    with manifest_tmp.open('x', encoding='utf-8') as stream:
        json.dump(manifest, stream, ensure_ascii=False, indent=2)
        stream.write('\n')
    manifest_tmp.rename(destination / 'manifest.json')
    return manifest


def validate_bundle(run, *, max_payload_bytes=MAX_PAYLOAD_BYTES):
    """원본 JSON을 해석하지 않고 파일·압축 내용의 연결과 크기를 검증한다."""
    run = Path(run).resolve()
    bundle = run / BUNDLE_NAME
    if bundle.resolve().parent != run:
        raise ValueError('재생 자료 폴더가 실행 경로를 벗어났습니다.')
    artifact, report_path = run / 'results.json', run / 'report.json'
    manifest_path, compressed_path = bundle / 'manifest.json', bundle / 'replay.json.gz'
    paths = (artifact, report_path, manifest_path, compressed_path)
    if any(p.is_symlink() or not p.is_file() for p in paths):
        raise ValueError('재생 자료의 필수 일반 파일이 없습니다.')
    versions = {p: file_version(p) for p in paths}
    manifest, report = small_json(manifest_path), small_json(report_path)
    require_completed(report)
    limit = min(max_payload_bytes, MAX_PAYLOAD_BYTES)
    if (manifest.get('version') != 1 or manifest.get('kind') != KIND
            or manifest.get('file') != compressed_path.name
            or type(manifest.get('payload_bytes')) is not int or not 0 < manifest['payload_bytes'] <= limit
            or manifest.get('summary') != report['summary'] or manifest.get('termination') != report['termination']
            or manifest.get('source_result_sha256') != report['result_sha256']
            or manifest.get('source_result_bytes') != artifact.stat().st_size
            or manifest.get('source_report_sha256') != file_sha(report_path)
            or file_sha(artifact) != report['result_sha256']
            or manifest.get('compressed_bytes') != compressed_path.stat().st_size
            or file_sha(compressed_path) != manifest.get('compressed_sha256')):
        raise ValueError('재생 자료와 원본 결과·완료 기록이 일치하지 않습니다.')
    digest, size = hashlib.sha256(), 0
    try:
        with gzip.open(compressed_path, 'rb') as stream:
            while chunk := stream.read(min(1024 * 1024, limit - size + 1)):
                size += len(chunk)
                if size > limit:
                    raise ValueError('재생 자료가 로컬 해제 크기 상한을 넘었습니다.')
                digest.update(chunk)
    except zlib.error as exc:
        raise ValueError('재생 자료의 압축 형식이 올바르지 않습니다.') from exc
    if size != manifest['payload_bytes'] or digest.hexdigest() != manifest.get('payload_sha256'):
        raise ValueError('재생 자료의 압축 해제 내용이 검증 기록과 다릅니다.')
    if any(file_version(p) != version for p, version in versions.items()):
        raise ValueError('검증 중 재생 자료 또는 원본 결과가 변경되었습니다.')
    return compressed_path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run_dir', type=Path)
    parser.add_argument('--streaming', action='store_true', help='ijson으로 원본을 항목별로 읽어 변환')
    args = parser.parse_args()
    if sys.platform.startswith('linux'):
        import resource
        limit = 6 * 1024 ** 3
        _, hard = resource.getrlimit(resource.RLIMIT_AS)
        if hard != resource.RLIM_INFINITY:
            limit = min(limit, hard)
        resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
    manifest = build(Path(__file__).resolve().parents[1], args.run_dir, streaming=args.streaming)
    print(json.dumps({'status': '로컬 재생 자료 생성 완료', 'summary': manifest['summary'],
                     'payload_bytes': manifest['payload_bytes'], 'compressed_bytes': manifest['compressed_bytes']}, ensure_ascii=False))


if __name__ == '__main__':
    main()
