"""모든 계단 입구의 폭·앞뒤 경계에서 실제 JuPedSim 인계를 대조한다."""
import argparse
import json
import math
from pathlib import Path

from shapely.geometry import Point

from persona_evac.integration.station_connectors import compile_network, NativePassage
from persona_evac.integration.station_dynamics import make_simulation, parameters, stair_mouth_lane


FAILED_POSITION = (136.5133724806977, 18.2922275597534)


def audit():
    network = compile_network(json.loads(Path('configs/scenarios/gaehwasan.json').read_text(encoding='utf-8')))
    result = {'failed_run': '20261110T090059', 'failed_position': FAILED_POSITION,
              'stairs': [], 'fixed_entries': []}
    for sid, stair in network['connectors'].items():
        if stair['kind'] != 'stairs':
            continue
        passage = NativePassage(stair, make_simulation, parameters)
        summary = {'id': sid, 'branches': len(passage.branches), 'points': 0,
                   'admitted': 0, 'rejected': 0, 'unsafe_claims': [], 'engine_errors': [],
                   'mouth_mismatches': [], 'source_floor_valid': 0}
        floor = network['geometry'][network['nodes'][stair['from_node']]['area']]
        for index, branch in enumerate(passage.branches):
            lanes = [(i, spec) for i, spec in enumerate(stair['native_lane_specs']) if spec['branch'] == index]
            half = stair['native_branch_width_m'] / 2 - .22
            offsets = {0., *(spec['offset'] for _, spec in lanes)}
            offsets.update((a[1]['offset']+b[1]['offset'])/2 for a, b in zip(lanes, lanes[1:]))
            offsets.update(sign*(half-delta) for sign in (-1, 1) for delta in (0., .00005, .0001, .000102, .001, .02))
            a, b = branch['path'][:2]
            dx, dy = b[0]-a[0], b[1]-a[1]
            length = math.hypot(dx, dy)
            points = [(a[0]+u*dx/length-lateral*dy/length,
                       a[1]+u*dy/length+lateral*dx/length)
                      for u in (-.15, -.1236275193022891, -.075, 0., .075, .15)
                      for lateral in sorted(offsets)]
            if sid == 'H_E' and index == 0:
                points.append(FAILED_POSITION)
            geometry = branch['bent_path'].geometry(stair['native_branch_width_m']) if branch['bent_path'] else None
            if geometry is None:
                from shapely.geometry import box
                geometry = box(-.6, -stair['native_branch_width_m']/2,
                               branch['length']+.6, stair['native_branch_width_m']/2)
            for pos in points:
                summary['points'] += 1
                source_valid = floor.contains(Point(pos)) and floor.boundary.distance(Point(pos)) > .22
                summary['source_floor_valid'] += int(source_valid)
                lane = min(lanes, key=lambda row: math.dist(pos, row[1]['entry'][:2]))[0]
                allowed = passage.can_enter(lane, pos)
                mouth = stair_mouth_lane(stair, pos)
                if mouth is not None and not passage.can_enter(mouth, pos):
                    summary['mouth_mismatches'].append({'position': pos, 'lane': mouth})
                if not allowed:
                    summary['rejected'] += 1
                    continue
                entry = passage.entry_coordinate(lane, pos)
                clearance = geometry.boundary.distance(Point(entry))
                if not geometry.contains(Point(entry)) or clearance <= .22:
                    summary['unsafe_claims'].append({'position': pos, 'clearance_m': clearance,
                                                     'source_floor_valid': source_valid, 'lane': lane})
                try:
                    assert passage.enter(1, lane, stair['speed_mps'], pos)
                except RuntimeError as error:
                    summary['engine_errors'].append({'position': pos, 'error': str(error),
                                                     'source_floor_valid': source_valid, 'lane': lane})
                    continue
                assert math.dist(passage.sample(1)[2], [*pos, a[2]]) < 1e-9
                summary['admitted'] += 1
                passage.release(1)
                passage.advance()
        result['stairs'].append(summary)
    # 연속 진입 대상이 아닌 외부 출구·개찰구도 실제 고정 인계점에서 검사한다.
    for sid, connector in network['connectors'].items():
        passage=NativePassage(connector,make_simulation,parameters)
        row={'id':sid,'kind':connector['kind'],'points':len(connector['native_lane_specs']),
             'admitted':0,'errors':[]}
        for lane in range(len(connector['native_lane_specs'])):
            try:
                if not passage.enter(1,lane,connector['speed_mps']):
                    row['errors'].append({'lane':lane,'error':'고정 진입점이 거부됐습니다.'});continue
            except RuntimeError as error:
                row['errors'].append({'lane':lane,'error':str(error)});continue
            row['admitted']+=1
            passage.release(1);passage.advance()
        result['fixed_entries'].append(row)
    result['totals'] = {key: sum(row[key] for row in result['stairs'])
                        for key in ('points', 'admitted', 'rejected', 'source_floor_valid')}
    result['totals'].update({key: sum(len(row[key]) for row in result['stairs'])
                             for key in ('unsafe_claims', 'engine_errors', 'mouth_mismatches')})
    result['totals']['fixed_points']=sum(row['points'] for row in result['fixed_entries'])
    result['totals']['fixed_errors']=sum(len(row['errors']) for row in result['fixed_entries'])
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', required=True)
    args = parser.parse_args()
    result = audit()
    Path(args.output).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({'totals': result['totals'], 'stairs': [
        {key: (len(value) if isinstance(value, list) else value) for key, value in row.items()}
        for row in result['stairs']]}, ensure_ascii=False))
    raise SystemExit(int(any(result['totals'][key] for key in ('unsafe_claims', 'engine_errors', 'mouth_mismatches', 'fixed_errors'))))
