from copy import deepcopy
import json
from types import SimpleNamespace

import pytest

from persona_evac.empirical.evacuation_speed import resolve_evacuation_speed
from persona_evac.integration.private_agents import PrivateController
from persona_evac.integration.station import StationRequest
from persona_evac.llm.private_decisions import private_schema, validate_private
from persona_evac.persona.full_profile import build_full_profile
from persona_evac.persona.population_inputs import file_hash, population_input_paths
from scripts.prepare_normal_population_200 import normal_age_quotas
from test_full_profile import estimates
from test_private_agents import sensor_fixture


def test_evacuation_speed_reflects_age_sex_running_and_determinism():
    m20 = resolve_evacuation_speed(persona_uuid="u-1", age=24, sex="남자", speed_tendency="normal")
    f20 = resolve_evacuation_speed(persona_uuid="u-1", age=24, sex="여자", speed_tendency="normal")
    m70 = resolve_evacuation_speed(persona_uuid="u-1", age=75, sex="남자", speed_tendency="normal")
    f80s = resolve_evacuation_speed(persona_uuid="u-1", age=82, sex="여자", speed_tendency="slow")

    assert m20 == resolve_evacuation_speed(persona_uuid="u-1", age=24, sex="남자", speed_tendency="normal")
    assert m20["desired_speed_mps"] >= 2.0
    assert f20["desired_speed_mps"] < m20["desired_speed_mps"]
    assert m70["desired_speed_mps"] < f20["desired_speed_mps"]
    assert f80s["desired_speed_mps"] < m70["desired_speed_mps"]
    assert 0.65 <= f80s["desired_speed_mps"] <= 1.05


def test_normal_age_quotas_form_bell_curve_summing_to_100_per_sex():
    quotas = normal_age_quotas(per_sex=100, mu=48.0, sigma=15.5)
    assert sum(quotas.values()) == 100
    assert quotas["40-49"] >= quotas["30-39"] >= quotas["20-29"]
    assert quotas["40-49"] >= quotas["60-69"] >= quotas["70-79"] >= quotas["80-89"]


def test_overtaking_observation_and_movement_when_enabled():
    _, space, r, _, _ = sensor_fixture()
    data = estimates()
    data["overtaking_tendency"]["level"] = "high"
    profile = build_full_profile({"uuid": "overtaker"}, data, 1, {"name": "x", "digest": "x"}, method="full_persona_v4")
    controller = PrivateController.__new__(PrivateController)
    controller.enable_overtaking = True
    controller.minds = {1: SimpleNamespace(space=space, profile=profile, memory=lambda *_: [])}
    r.update(
        agent={"agent_id": 1, "desired_speed_mps": 2.3, "distance_walked_m": 2.0},
        area="hall",
        target="explore:none",
        goal=(12.0, 2.0),
        wait_streak=0,
    )
    space.last_visible_people = [
        {"id": 2, "area": "hall", "position": [4.0, 2.1], "observed_speed_mps": 0.95}
    ]
    obs = controller.observation(r, 1.0)
    assert obs["front_observation"] == {"slower_walker_and_clear_side_observed": True}
    assert "overtake" in obs["allowed_movements"]
    assert "overtake" in private_schema([obs])["properties"]["1"]["properties"]["movement"]["enum"]
    validated = validate_private({"1": {"priority": "environment", "movement": "overtake", "memory": [], "observations": []}}, [obs])
    assert validated[0]["requested_movement"] == "overtake"


def test_station_request_and_population_id_resolution(tmp_path):
    req = StationRequest(agent_count=200, profile_method="full_persona_v4", enable_overtaking=True)
    assert req.enable_overtaking is True
    base = tmp_path / "output/gaehwasan/persona_source.json"
    cfg = tmp_path / "configs/scenarios/gaehwasan.json"
    base.parent.mkdir(parents=True)
    cfg.parent.mkdir(parents=True)
    base.write_text(json.dumps({"variants": {"C": []}}), encoding="utf-8")
    cfg.write_text(json.dumps({"spawn_points": []}), encoding="utf-8")

    pop_dir = base.parent / "populations/200_normal_evac"
    pop_dir.mkdir(parents=True)
    (pop_dir / "persona_source.json").write_text("{}", encoding="utf-8")
    (pop_dir / "scenario.json").write_text("{}", encoding="utf-8")
    (pop_dir / "preparation.json").write_text(
        json.dumps(
            {
                "status": "prepared_not_run",
                "count": 200,
                "base_source_sha256": file_hash(base),
                "base_config_sha256": file_hash(cfg),
                "prepared_files": {
                    "persona_source.json": file_hash(pop_dir / "persona_source.json"),
                    "scenario.json": file_hash(pop_dir / "scenario.json"),
                },
            }
        ),
        encoding="utf-8",
    )
    selected_src, selected_cfg = population_input_paths(base, cfg, 200, population_id="200_normal_evac")
    assert selected_src == pop_dir / "persona_source.json"
    assert selected_cfg == pop_dir / "scenario.json"


def test_area_spot_clear_guards_against_previous_tick_neighborhood_overlap():
    import jupedsim as jps
    from shapely.geometry import Polygon
    from persona_evac.integration.station_dynamics import RADIUS, _area_spot_clear, parameters

    poly = Polygon([(0, 0), (20, 0), (20, 20), (0, 20)])
    sim = jps.Simulation(model=jps.AnticipationVelocityModel(rng_seed=1), geometry=poly, dt=0.05)
    stage = sim.add_waypoint_stage((15.0, 5.0), 0.2)
    journey = sim.add_journey(jps.JourneyDescription([stage]))
    aid = sim.add_agent(parameters((5.0, 5.0), journey, stage, 2.8))
    area = {"sim": sim, "prev_positions": {}}
    for _ in range(5):
        area["prev_positions"] = {a.id: tuple(a.position) for a in sim.agents()}
        sim.iterate()
    curr = sim.agent(aid).position
    pos = (curr[0] - (2 * RADIUS + 0.09), curr[1])
    assert area["prev_positions"][aid] != curr
    assert _area_spot_clear(area, pos) is False

    area["prev_positions"] = {a.id: tuple(a.position) for a in sim.agents()}
    sim.iterate()
    assert _area_spot_clear(area, pos) is True
    guard_id = sim.add_agent(parameters(pos, journey, stage, 0.0))
    assert guard_id != aid


def test_experimental_profiles_initializes_wall_s_without_prepare(tmp_path):
    from persona_evac.persona.experimental_profile import ExperimentalProfiles

    provider = ExperimentalProfiles(tmp_path, method="full_persona_v4")
    assert provider.wall_s == 0.0
