"""저장된 궤적에서 시설 입구의 장기 정체를 찾는다. 원인을 자동 단정하지 않는다."""
import math
from bisect import bisect_right
from collections import defaultdict


def audit_connector_approaches(result, network, minimum_duration_s=30., radius_m=.75, extent_m=.25):
    entrances = defaultdict(list)
    for sid, connector in network['connectors'].items():
        floor = network['nodes'][connector['from_node']]['floor']
        entrances[floor].extend((sid, tuple(lane['entry'][:2])) for lane in connector['native_lane_specs'])
    finish = result['summary']['total_time_s']
    episodes = []
    for agent in result['agents']:
        current = None
        visibility = agent.get('visibility_blocked_history', [])
        visibility_times = [row['time_s'] for row in visibility]

        def flush():
            if current and current['end_s'] - current['start_s'] >= minimum_duration_s:
                episodes.append(current)

        for segment in agent['segments']:
            if segment['status'] not in {'walking', 'queueing'}:
                flush(); current = None
                continue
            a, b = segment['from'], segment['to']
            start, end = segment['start'], segment['end']
            for now in range(math.ceil(start - 1e-8), math.ceil(end - 1e-8)):
                fraction = (now - start) / (end - start)
                pos = tuple(a[k] + fraction * (b[k] - a[k]) for k in ('x', 'y'))
                nearby = [(math.dist(pos, entry), sid) for sid, entry in entrances[a['floor']]]
                distance, sid = min(nearby, default=(math.inf, None))
                if distance > radius_m:
                    flush(); current = None
                    continue
                if (current and current['connector_id'] == sid and now - current['end_s'] <= 1.01
                        and math.dist(pos, current['position']) <= extent_m):
                    current['end_s'] = float(now)
                else:
                    flush()
                    index = bisect_right(visibility_times, now) - 1
                    current = {'agent_id': agent['agent_id'], 'connector_id': sid,
                               'kind': network['connectors'][sid]['kind'], 'floor': a['floor'],
                               'start_s': float(now), 'end_s': float(now), 'position': list(pos),
                               'visibility_blocked_at_start': visibility[index]['blocked'] if index >= 0 else None}
        flush()
    for episode in episodes:
        episode['duration_s'] = episode['end_s'] - episode['start_s']
        episode['unresolved_at_end'] = episode['end_s'] >= finish - 1.01
        episode['nearby_stalled_agents'] = sorted({other['agent_id'] for other in episodes
            if other['agent_id'] != episode['agent_id'] and other['connector_id'] == episode['connector_id']
            and min(other['end_s'], episode['end_s']) - max(other['start_s'], episode['start_s']) >= minimum_duration_s
            and math.dist(other['position'], episode['position']) <= .65})
        episode['connector_entries_during_stall'] = sum(
            p['stair_id'] == episode['connector_id'] and episode['start_s'] <= p['entry'] <= episode['end_s']
            for p in result.get('passages', []))
    unresolved = [row for row in episodes if row['unresolved_at_end']]
    return {'passed': not episodes, 'people_checked': len(result['agents']),
            'connectors_checked': len(network['connectors']),
            'criteria': {'minimum_duration_s': minimum_duration_s, 'entry_radius_m': radius_m,
                         'maximum_displacement_from_anchor_m': extent_m, 'sample_interval_s': 1.},
            'long_stalls': episodes, 'unresolved_stalls': unresolved,
            'interpretation': '도중에 해소되어도 30초 이상 입구 정체가 있으면 자동 통과하지 않습니다. 용량 대기·시야 차단·교착의 원인은 별도 확인하며 전원 대피를 요구하는 검사가 아닙니다.'}
