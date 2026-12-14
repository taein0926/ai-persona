"""층 보행과 연결 통로의 별도 엔진 사이에서도 실제 3D 몸 간격을 검사한다."""
import argparse
import hashlib
import json
from pathlib import Path

import numpy as np


def audit(result, dt=.05, minimum_center_distance=.43):
    agents = result['agents']
    duration = result['summary']['total_time_s']
    times = np.arange(round(duration / dt)) * dt
    xyz = np.full((len(times), len(agents), 3), np.nan)
    active = np.zeros((len(times), len(agents)), dtype=bool)
    native = np.zeros_like(active)
    elevations = {f['id']: f['elevation_m'] for f in result['scenario']['floors']}
    indices = {a['agent_id']: i for i, a in enumerate(agents)}

    def bounds(start, end):
        return max(0, int(np.ceil(start / dt - 1e-6))), min(len(times), int(np.ceil(end / dt - 1e-6)))

    for index, agent in enumerate(agents):
        for segment in agent['segments']:
            if segment['status'] in {'evacuated', 'on_stairs'}:
                continue
            start, end = segment['start'], segment['end']
            first, last = bounds(start, end)
            floor = segment['from']['floor']
            if last <= first or floor not in elevations:
                continue
            fraction = (times[first:last] - start) / (end - start)
            a = np.array([segment['from'][key] for key in ('x', 'y')])
            b = np.array([segment['to'][key] for key in ('x', 'y')])
            xyz[first:last, index, :2] = a + fraction[:, None] * (b - a)
            xyz[first:last, index, 2] = elevations[floor]
            active[first:last, index] = True
    for passage in result['passages']:
        index = indices[passage['agent_id']]
        first, last = bounds(passage['entry'], passage['exit'] if passage['exit'] is not None else duration)
        motion = np.asarray(passage['native_motion'])
        for coordinate in range(3):
            xyz[first:last, index, coordinate] = np.interp(times[first:last], motion[:, 0], motion[:, coordinate + 1])
        active[first:last, index] = True
        native[first:last, index] = True
    minimum = float('inf')
    checks = 0
    violations = {}
    ids = [a['agent_id'] for a in agents]
    for frame, now in enumerate(times):
        on_passage = np.flatnonzero(active[frame] & native[frame])
        on_floor = np.flatnonzero(active[frame] & ~native[frame])
        if not len(on_passage) or not len(on_floor):
            continue
        distances = np.linalg.norm(xyz[frame, on_passage, None] - xyz[frame, on_floor][None, :, :], axis=2)
        checks += distances.size
        minimum = min(minimum, float(distances.min()))
        for a, b in zip(*np.where(distances < minimum_center_distance)):
            pair = (ids[on_passage[a]], ids[on_floor[b]])
            row = violations.setdefault(pair, {'passage_agent_id': pair[0], 'floor_agent_id': pair[1],
                'first_s': float(now), 'last_s': float(now), 'minimum_center_distance_m': float('inf'), 'pair_steps': 0})
            row['last_s'] = float(now)
            row['pair_steps'] += 1
            row['minimum_center_distance_m'] = min(row['minimum_center_distance_m'], float(distances[a, b]))
    return {'passed': not violations, 'people_checked': len(agents), 'pair_checks': checks,
            'dt_s': dt, 'minimum_allowed_center_distance_m': minimum_center_distance,
            'minimum_center_distance_m': minimum if checks else None, 'violations': list(violations.values()),
            'scope': '저장된 층별 궤적과 연결 통로 XYZ를 0.05초 간격으로 대조한 통로-층 사람 간격 검사. 동일 엔진 안의 간격은 별도 감사에서 확인한다.'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('result', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    raw = args.result.read_bytes()
    report = audit(json.loads(raw))
    report['artifact_sha256'] = hashlib.sha256(raw).hexdigest()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open('x', encoding='utf-8') as out:
        json.dump(report, out, ensure_ascii=False, indent=2)
    print(json.dumps(report, ensure_ascii=False))
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
