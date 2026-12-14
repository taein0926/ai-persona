from types import SimpleNamespace

from persona_evac.integration.station_dynamics import portal_entry_clear


def clear(origin, other, entry=(0., 0.)):
    people = [SimpleNamespace(id=1, position=origin), SimpleNamespace(id=2, position=other)]
    sim = SimpleNamespace(agent=lambda aid: people[aid-1], agents=lambda: people)
    connector = {'native_lane_specs': [{'entry': [*entry, 4.]}]}
    return portal_entry_clear(sim, 1, connector, 0)


def test_floor_separation_alone_does_not_make_connector_entry_safe():
    # 층의 두 몸은 떨어져 있어도 진입점에 좌표를 맞추면 겹치는 경우다.
    assert not clear((0., .08), (0., -.414))
    assert clear((0., .08), (0., -.53))


def test_entry_clearance_checks_the_transfer_segment_and_not_own_body():
    assert not clear((0., 0.), (.5, .4), entry=(1., 0.))
    assert clear((0., 0.), (.5, .6), entry=(1., 0.))
    assert clear((0., 0.), (.53, 0.))


def test_body_in_old_45_to_52cm_blind_band_can_yield():
    import jupedsim as jps
    from shapely.geometry import box
    from persona_evac.integration.station_dynamics import make_simulation,parameters,plan_portal_approach_yield
    geometry=box(0,0,8,8);sim=make_simulation(geometry);goal=(4.,4.)
    stage=sim.add_waypoint_stage(goal,.07);journey=sim.add_journey(jps.JourneyDescription([stage]))
    blocker=sim.add_agent(parameters((3.53,4.),journey,stage,1.))
    nearest=sim.add_agent(parameters((4.,4.),journey,stage,1.))
    connector={'native_lane_specs':[{'entry':[4.,4.,0.]}]}
    assert not portal_entry_clear(sim,nearest,connector,0)
    decision=plan_portal_approach_yield(sim,geometry,blocker,goal,stage)
    assert decision['yielding_jps_id']==blocker and decision['waypoints']
