"""보존된 원본 FireField로 화면용 FDS 자료만 생성하고 메모리 사용을 기록한다."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import resource
import sys
import time
import traceback
from uuid import uuid4
import zipfile


def sha(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def write_json(path, value):
    with path.open('x', encoding='utf-8', buffering=1024 * 1024) as stream:
        json.dump(value, stream, ensure_ascii=False, allow_nan=False)
        stream.write('\n')


def memory_available():
    rows = dict(line.split(':', 1) for line in Path('/proc/meminfo').read_text().splitlines())
    return int(rows['MemAvailable'].strip().split()[0]) * 1024


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source-run', type=Path, required=True)
    parser.add_argument('--fds-dir', type=Path, required=True)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    run, fds = args.source_run.resolve(), args.fds_dir.resolve()
    if not run.is_relative_to(root / 'output/simulation_runs') or not fds.is_relative_to(root / 'output/fds'):
        raise ValueError('프로젝트 안의 보존 실행과 FDS 경로만 허용합니다.')
    destination = root / 'output/runtime/stair_fire_recovery_20261106'
    destination.mkdir(parents=True, exist_ok=True)
    name = 'replay_' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S') + '_' + uuid4().hex[:8]
    artifact = destination / (name + '.json')
    report_path = destination / (name + '.report.json')
    source_root = run / 'workspace/src'
    config_path = run / 'inputs/scenario.json'
    original_manifest = json.loads((run / 'manifest.json').read_bytes())
    source_files = {p.relative_to(source_root).as_posix(): sha(p) for p in sorted(source_root.rglob('*.py'))}
    for relative, digest in source_files.items():
        if original_manifest['input_files']['src/' + relative] != digest:
            raise ValueError('실행 당시 소스 해시가 다릅니다: ' + relative)
    if original_manifest['config_sha256'] != sha(config_path):
        raise ValueError('실행 당시 시나리오 해시가 다릅니다.')
    fds_files = {name: sha(fds / name) for name in ('scenario.json', 'gaehwasan.fds',
                 'derived/fields.npz', 'derived/metadata.json', 'validation.json')}
    for relative, digest in fds_files.items():
        if original_manifest['fds_files'][relative] != digest:
            raise ValueError('실행 당시 FDS 해시가 다릅니다: ' + relative)
    config = json.loads(config_path.read_bytes())
    metadata = json.loads((fds / 'derived/metadata.json').read_bytes())
    if metadata['time_end_s'] != 500 or config['fire']['time_end_s'] != 500:
        raise ValueError('500초 FDS 자료가 필요합니다.')
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(source_root))
    os.environ['OPENBLAS_NUM_THREADS'] = '1'
    os.environ['OMP_NUM_THREADS'] = '1'
    # 물리 계산과 모델을 적재하지 않으며, 독립 프로세스의 주소 공간도 제한한다.
    address_space_limit = 3 * 1024 ** 3
    resource.setrlimit(resource.RLIMIT_AS, (address_space_limit, address_space_limit))
    import numpy as np
    from persona_evac.integration.fds_environment import FireField
    from persona_evac.integration.station_geometry import floor_geometry

    with zipfile.ZipFile(fds / 'derived/fields.npz') as archive:
        array_bytes = sum(entry.file_size for entry in archive.infolist())
        with archive.open('times.npy') as stream:
            version = np.lib.format.read_magic(stream)
            shape, _, _ = (np.lib.format.read_array_header_1_0(stream) if version == (1, 0)
                           else np.lib.format.read_array_header_2_0(stream))
        frame_upper = shape[0] + 2
        with archive.open('volume_k.npy') as stream:
            version = np.lib.format.read_magic(stream)
            volume_shape, _, _ = (np.lib.format.read_array_header_1_0(stream) if version == (1, 0)
                                  else np.lib.format.read_array_header_2_0(stream))
    cell_upper = 0
    for floor in config['floors']:
        xmin, ymin, xmax, ymax = floor_geometry(floor).bounds
        cell_upper += math.ceil((xmax - math.floor(xmin)) / 2) * math.ceil(ymax - math.floor(ymin))
    voxel_upper = math.prod(volume_shape[1:])
    # Python 부동소수·목록 항목, 임시 표본 사전, 해시·모듈 여유를 포함한 보수적 추정.
    estimated_peak = (array_bytes + cell_upper * frame_upper * 80 + voxel_upper * 126 * 40
                      + cell_upper * 2048 + 384 * 1024 ** 2)
    available = memory_available()
    report = {'status': '사전 검사 완료', 'display_only': True,
              'evacuation_simulation_completed': False, 'source_run': str(run),
              'artifact': str(artifact), 'duration_s': 500, 'source_files_sha256': source_files,
              'source_tree_sha256': hashlib.sha256(json.dumps(source_files, sort_keys=True).encode()).hexdigest(),
              'config_sha256': sha(config_path), 'fds_files_sha256': fds_files,
              'generator_sha256': sha(__file__), 'array_uncompressed_bytes': array_bytes,
              'cell_upper_bound': cell_upper, 'frame_upper_bound': frame_upper,
              'voxel_upper_bound': voxel_upper, 'estimated_peak_bytes': estimated_peak,
              'available_memory_before_bytes': available, 'address_space_limit_bytes': address_space_limit,
              'started_at': datetime.now(timezone.utc).isoformat(),
              'notice': 'FDS 표시 전용 자료입니다. 인원 이동·AI 판단·대피 시뮬레이션을 실행하지 않았습니다.'}
    write_json(destination / (name + '.preflight.json'), report)
    if estimated_peak > address_space_limit * 0.75 or available < estimated_peak + 1024 ** 3:
        raise MemoryError('보수적 예상 메모리가 독립 실행의 안전 여유를 넘습니다.')
    print(json.dumps({k: report[k] for k in ('status', 'estimated_peak_bytes', 'available_memory_before_bytes', 'artifact')}, ensure_ascii=False), flush=True)
    started = time.perf_counter()
    try:
        field = FireField(config, fds / 'derived', fds / 'gaehwasan.fds')
        loaded = time.perf_counter()
        print(json.dumps({'status': 'FDS 적재 완료·표시 자료 생성 중', 'load_wall_s': loaded-started}, ensure_ascii=False), flush=True)
        replay = field.replay(config, 500)
        generated = time.perf_counter()
        if replay['frames'][-1]['time_s'] != 500 or replay['volume']['frames'][-1]['time_s'] != 500:
            raise ValueError('화면 자료가 500초까지 생성되지 않았습니다.')
        write_json(artifact, replay)
        saved = time.perf_counter()
        report.update(status='표시 전용 자료 생성 완료', artifact_sha256=sha(artifact),
                      artifact_bytes=artifact.stat().st_size, cell_count=len(replay['cells']),
                      frame_count=len(replay['frames']), voxel_count=len(replay['volume']['voxels']),
                      volume_frame_count=len(replay['volume']['frames']), load_wall_s=loaded-started,
                      replay_wall_s=generated-loaded, write_wall_s=saved-generated,
                      wall_s=saved-started, peak_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
        preserved = (sha(config_path) == report['config_sha256']
                     and all(sha(source_root / p) == digest for p, digest in source_files.items())
                     and all(sha(fds / p) == digest for p, digest in fds_files.items()))
        report['original_inputs_unchanged'] = preserved
        if not preserved:
            raise ValueError('원본 입력 또는 코드 해시가 실행 중 달라졌습니다.')
    except BaseException as exc:
        report.update(status='실패', error=repr(exc), wall_s=time.perf_counter()-started,
                      peak_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
        traceback.print_exc()
        raise
    finally:
        report['finished_at'] = datetime.now(timezone.utc).isoformat()
        write_json(report_path, report)
        summary = {key: value for key, value in report.items()
                   if key not in ('source_files_sha256', 'fds_files_sha256')}
        summary['report'] = str(report_path)
        print(json.dumps(summary, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
