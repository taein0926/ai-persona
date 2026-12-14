from scripts.audit_portal_boundaries import audit


def result(distance, height=4.):
    return {'summary': {'total_time_s': 1.}, 'scenario': {'floors': [{'id': 'B1', 'elevation_m': 4.}]},
        'agents': [{'agent_id': 1, 'segments': [{'status': 'on_stairs', 'start': 0., 'end': 1.}]},
                   {'agent_id': 2, 'segments': [{'status': 'walking', 'start': 0., 'end': 1.,
                    'from': {'floor': 'B1', 'x': distance, 'y': 0.}, 'to': {'floor': 'B1', 'x': distance, 'y': 0.}}]}],
        'passages': [{'agent_id': 1, 'entry': 0., 'exit': 1., 'native_motion': [[0., 0., 0., height], [1., 0., 0., height]]}]}


def test_overlap_between_two_separate_simulations_is_detected():
    report = audit(result(.41))
    assert not report['passed'] and report['violations'][0]['pair_steps'] == 20
    assert report['violations'][0]['floor_agent_id'] == 2


def test_body_separation_and_actual_height_are_respected():
    assert audit(result(.44))['passed']
    assert audit(result(0., height=5.))['passed']
