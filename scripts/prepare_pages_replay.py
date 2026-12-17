"""완료된 로컬 재생 자료에서 GitHub Pages용 재생 자료를 만든다."""
import argparse
import gzip
import json
from pathlib import Path

from .build_pages import MAX_PAYLOAD_BYTES, ROOT, pick, replay_manifest
from .build_saved_run_replay import validate_bundle


def prepare(run, destination):
    if destination.resolve() == run.resolve() or destination.is_relative_to(run):
        raise ValueError('원본 실행 폴더 밖에 공개 재생 자료를 생성해야 합니다.')
    verified = validate_bundle(run, max_payload_bytes=MAX_PAYLOAD_BYTES)
    with gzip.open(verified, 'rb') as stream:
        data = json.load(stream)
    status = data.pop('artifact_status')
    if status['history_run_id'] != run.name:
        raise ValueError('저장 실행 번호와 재생 자료가 일치하지 않습니다.')
    data.pop('source', None)
    data.pop('performance', None)
    data.pop('noncompletion', None)
    data.pop('calculation_available', None)
    data['computation'] = {'run_id': run.name}
    for decision in data['decisions']:
        decision.pop('error', None)
    active_fire = data['fire'].get('enabled') or data['fire'].get('metadata', {}).get('fire')
    fire_mode = 'off'
    if active_fire:
        fire_mode = 'stair_fire' if data['scenario'].get('station_slug') == 'gaehwasan_stair_fire' else 'fds'
    payload = json.dumps(data, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode()
    if len(payload) > MAX_PAYLOAD_BYTES:
        raise ValueError('정적 재생 자료가 브라우저 로딩 한도를 넘었습니다.')
    compressed = gzip.compress(payload, compresslevel=6, mtime=0)
    manifest = replay_manifest(compressed, payload, data['summary'], status['artifact_sha256'],
                               data['implementation_sha256'])
    manifest.update(source_run_id=run.name, fire_mode=fire_mode, behavior_mode=data['behavior']['mode'],
                    requested_duration_s=int(data['termination']['requested_duration_s']))
    destination.mkdir(parents=True, exist_ok=False)
    (destination / 'replay.json.gz').write_bytes(compressed)
    (destination / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n',
                                              encoding='utf-8', newline='\n')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run', type=Path, help='완료된 로컬 실행 폴더')
    parser.add_argument('destination', type=Path, help='새 공개 재생 자료 폴더')
    args = parser.parse_args()
    run = args.run.resolve()
    if run.parent != ROOT / 'output/simulation_runs':
        parser.error('프로젝트 안의 저장 실행 폴더를 지정해 주세요.')
    prepare(run, args.destination.resolve())
