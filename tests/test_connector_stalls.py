from persona_evac.integration.connector_stalls import audit_connector_approaches


def fixture(kind='stairs', status='walking', duration=60):
    network = {'nodes': {'entry': {'floor': 'B1'}}, 'connectors': {
        'S': {'kind': kind, 'from_node': 'entry', 'native_lane_specs': [{'entry': [0., 0., 4.]}]}}}
    agents = [{'agent_id': aid, 'segments': [{'start': 0., 'end': duration, 'status': status,
                'from': {'floor': 'B1', 'x': x, 'y': 0.}, 'to': {'floor': 'B1', 'x': x, 'y': 0.}}]}
              for aid, x in [(1, -.22), (2, .22)]]
    return {'agents': agents, 'summary': {'total_time_s': duration}, 'passages': []}, network


def test_stair_and_gate_long_contact_stalls_fail_the_audit():
    for kind in ('stairs', 'fare_gate', 'exit'):
        result, network = fixture(kind)
        report = audit_connector_approaches(result, network)
        assert not report['passed']
        assert [row['agent_id'] for row in report['unresolved_stalls']] == [1, 2]
        assert report['unresolved_stalls'][0]['nearby_stalled_agents'] == [2]


def test_short_wait_and_intentional_wait_do_not_fail():
    for status, duration in [('walking', 20), ('queueing', 20), ('waiting', 60), ('incapacitated', 60)]:
        result, network = fixture(status=status, duration=duration)
        assert audit_connector_approaches(result, network)['passed']


def test_resolved_long_stall_also_blocks_automatic_activation():
    result, network = fixture()
    for agent in result['agents']:
        agent['segments'][0]['end'] = 40
        agent['segments'].append({'start': 40., 'end': 60., 'status': 'on_stairs'})
    report = audit_connector_approaches(result, network)
    assert not report['passed'] and len(report['long_stalls']) == 2
    assert not report['unresolved_stalls']


def test_other_floor_and_agents_away_from_entry_are_excluded():
    result, network = fixture()
    result['agents'][0]['segments'][0]['from']['floor'] = 'B2'
    result['agents'][1]['segments'][0]['from']['x'] = 3.
    result['agents'][1]['segments'][0]['to']['x'] = 3.
    assert not audit_connector_approaches(result, network)['long_stalls']
