import json
import math
from pathlib import Path

from shapely.geometry import Point, LineString

from persona_evac.integration.station_connectors import compile_network, NativePassage
from persona_evac.integration.station_dynamics import make_simulation, parameters


def test_recorded_landing_collision_is_not_walkable_floor_space():
    network = compile_network(json.loads(Path('configs/scenarios/gaehwasan.json').read_bytes()))
    # 16번이 A_E를 올라오던 69초에 41번이 서 있던 위치는 상부 경사면 내부다.
    assert not network['geometry']['hall_paid'].buffer(-.22).covers(Point(106.30932371175936, 27.739786427989735))
    # 90번과 95번이 B_E 도착부에서 겹쳤던 위치도 동일하다.
    assert not network['geometry']['hall_paid'].buffer(-.22).covers(Point(106.23618112501468, 8.999686413070446))


def test_stair_flights_are_excluded_on_both_floors_but_handoffs_remain_valid():
    network = compile_network(json.loads(Path('configs/scenarios/gaehwasan.json').read_bytes()))
    for connector in network['connectors'].values():
        if connector['kind'] != 'stairs':
            continue
        for key, role in [('from_node', 'lower'), ('to_node', 'upper')]:
            node = network['nodes'][connector[key]]
            if node['floor'] == 'OUTSIDE':
                continue
            geometry = network['geometry'][node['area']]
            flights = [f for f in connector.get('flights', []) if f['role'] == role]
            if not flights:
                flights = [{'path_xyz': connector['path_xyz'], 'width_m': connector['width_m']}]
            for flight in flights:
                shaft = LineString([p[:2] for p in flight['path_xyz']]).buffer(flight['width_m']/2, cap_style=2)
                assert geometry.intersection(shaft).area < 1e-6
            endpoint = 'entry' if role == 'lower' else 'destination'
            assert any(geometry.buffer(-.24).covers(Point(lane[endpoint][:2])) for lane in connector['native_lane_specs'])


def test_arriving_stair_body_and_floor_pedestrian_keep_separation():
    import jupedsim as jps
    network = compile_network(json.loads(Path('configs/scenarios/gaehwasan.json').read_bytes()))
    connector = network['connectors']['A_E']
    lane = 5
    endpoint = connector['native_lane_specs'][lane]['destination']
    sim = make_simulation(network['geometry']['hall_paid'])

    def add(pos, goal, speed):
        stage = sim.add_waypoint_stage(goal, .07)
        return sim.add_agent(parameters(pos, sim.add_journey(jps.JourneyDescription([stage])), stage, speed))

    guard = add(endpoint[:2], endpoint[:2], 0.)
    # 경사면 가장자리에서 24cm 떨어져 도착 지점으로 접근하는 보행자.
    edge_x = connector['path_xyz'][-1][0] - .24
    neighbor = add((edge_x, endpoint[1] + .9), endpoint[:2], 1.2)
    passage = NativePassage(connector, make_simulation, parameters)
    assert passage.enter(1, lane, connector['speed_mps'])
    passage.release_landing(1)
    minimum = math.inf
    for tick in range(1600):
        passage.advance()
        sim.iterate()
        distance = math.dist(passage.sample(1)[2], (*sim.agent(neighbor).position, 4.))
        minimum = min(minimum, distance)
        assert distance >= .43, (tick * .05, distance)
        if passage.ready(1):
            break
    assert passage.ready(1) and minimum < .7
    assert math.dist(sim.agent(guard).position, sim.agent(neighbor).position) >= .43
