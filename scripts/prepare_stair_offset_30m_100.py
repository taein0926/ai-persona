"""200_normal_evac 앞 100명을 4개 계단(A_W, A_E, B_W, B_E) 입구에서 서측(-30m)·동측(+30m)으로 30m 떨어진 지점에 각 25명씩 배치해 준비한다."""
from __future__ import annotations

from collections import Counter
from copy import deepcopy
import json
import math
from pathlib import Path
import statistics

from shapely.geometry import LineString, Point, box
from shapely.ops import unary_union

from persona_evac.integration.fds_environment import geometry_hash
from persona_evac.integration.station import StationRequest, initialize_station
from persona_evac.integration.station_connectors import compile_network
from persona_evac.integration.station_dynamics import PORTAL_CLEARANCE, RADIUS, make_simulation, parameters, pedestrian_geometry
from persona_evac.integration.station_layout import stair_path
from persona_evac.llm.ollama import atomic_json
from persona_evac.persona.population_inputs import file_hash

ROOT = Path(__file__).resolve().parents[1]
STAIR_SPECS = (
    ("A_W", "A", -1),
    ("A_E", "A", 1),
    ("B_W", "B", -1),
    ("B_E", "B", 1),
)


def build_stair_offset_spawns(
    config: dict,
    offset_m: float = 30.0,
    per_stair: int = 25,
    step_m: float = 0.75,
) -> tuple[list[dict], dict]:
    net = compile_network(config)
    fx, fy, fw, fh = config["fire"]["rect"]
    footprints = unary_union([
        LineString([p[:2] for p in stair_path(config, st)]).buffer(st["width_m"] / 2 + 0.35, cap_style=2)
        for st in config["stairs"]
        if config["nodes"][st["from_node"]]["floor"] == "B2"
    ])
    center_geoms = {}
    for area in ("A", "B"):
        geom = net["geometry"][area]
        if config["fire"]["floor"] == "B2":
            geom = geom.difference(box(fx, fy, fx + fw, fy + fh))
        center_geoms[area] = pedestrian_geometry(geom).buffer(-RADIUS - 0.02)

    per_stair_points: dict[str, list[dict]] = {}
    stair_summaries: dict[str, dict] = {}
    for sid, area, sign in STAIR_SPECS:
        mouth = net["nodes"][net["connectors"][sid]["from_node"]]
        target_x = round(mouth["x"] + sign * offset_m, 4)
        slice_geom = center_geoms[area].intersection(LineString([(target_x, -100.0), (target_x, 100.0)]))
        if slice_geom.is_empty:
            raise ValueError(f"{sid}: 목표 x={target_x} 단면이 승강장 유효 영역과 겹치지 않습니다.")
        target_y = round((slice_geom.bounds[1] + slice_geom.bounds[3]) / 2.0, 4)

        candidates = []
        for r in range(-8, 9):
            x = round(target_x + r * step_m, 4)
            for c in range(-8, 9):
                y = round(target_y + c * step_m, 4)
                pt = Point(x, y)
                if center_geoms[area].covers(pt) and not footprints.covers(pt):
                    candidates.append((math.hypot(x - target_x, y - target_y), x, y))
        candidates.sort()
        chosen = candidates[:per_stair]
        if len(chosen) < per_stair:
            raise ValueError(f"{sid}: 30m 이격 지점 유효 시작 위치가 부족합니다 ({len(chosen)} < {per_stair}).")
        per_stair_points[sid] = [
            {"floor": "B2", "x": x, "y": y, "area": area, "cluster_stair": sid}
            for _, x, y in chosen
        ]
        xs = [x for _, x, _ in chosen]
        ys = [y for _, _, y in chosen]
        dxs = [abs(x - mouth["x"]) for _, x, _ in chosen]
        dists = [math.hypot(x - mouth["x"], y - mouth["y"]) for _, x, y in chosen]
        stair_summaries[sid] = {
            "count": len(chosen),
            "area": area,
            "target_x": target_x,
            "target_y": target_y,
            "x_range": [round(min(xs), 4), round(max(xs), 4)],
            "y_range": [round(min(ys), 4), round(max(ys), 4)],
            "min_dx_from_mouth_m": round(min(dxs), 3),
            "max_dx_from_mouth_m": round(max(dxs), 3),
            "min_dist_to_mouth_m": round(min(dists), 3),
            "max_dist_to_mouth_m": round(max(dists), 3),
        }

    # 라운드로빈 교차 배치로 4개 계단 군집 간 성별·연령·친숙도·성향 균형 유지
    spawns: list[dict] = []
    for i in range(per_stair):
        for sid, _, _ in STAIR_SPECS:
            spawns.append(per_stair_points[sid][i])

    min_gap = min(
        math.dist((a["x"], a["y"]), (b["x"], b["y"]))
        for i, a in enumerate(spawns)
        for b in spawns[i + 1 :]
        if a["area"] == b["area"]
    )
    if min_gap < PORTAL_CLEARANCE:
        raise ValueError(f"시작 간격이 최소 허용 간격보다 작습니다: {min_gap:.3f} < {PORTAL_CLEARANCE:.3f}")
    return spawns, {"per_stair": stair_summaries, "min_pair_gap_m": round(min_gap, 4)}


def main() -> None:
    base_source_path = ROOT / "output/gaehwasan/persona_source.json"
    base_config_path = ROOT / "configs/scenarios/gaehwasan.json"
    normal_source_path = ROOT / "output/gaehwasan/populations/200_normal_evac/persona_source.json"
    out_dir = ROOT / "output/gaehwasan/populations/100_stair_offset_30m_25"
    out_dir.mkdir(parents=True, exist_ok=True)

    normal_source = json.loads(normal_source_path.read_bytes())
    base_config = json.loads(base_config_path.read_bytes())

    agents = deepcopy(normal_source["variants"]["C"][:100])
    for idx, agent in enumerate(agents):
        agent["agent_slot"] = idx
        agent["agent_id"] = idx + 1

    cluster_source = deepcopy(normal_source)
    cluster_source["experiment_id"] = "station-normal-evac-100-stair-offset-30m-25"
    cluster_source["variants"] = {"C": agents}

    spawns, spawn_summary = build_stair_offset_spawns(base_config, offset_m=30.0, per_stair=25, step_m=0.75)
    cluster_config = deepcopy(base_config)
    cluster_config["spawn_points"] = spawns
    if geometry_hash(cluster_config) != geometry_hash(base_config):
        raise ValueError("공간·화재 형상 해시가 기본 개화산역 FDS 입력과 일치하지 않습니다.")

    # JuPedSim 초기 삽입 검증 (시뮬레이션 시간 진행 0초)
    net = compile_network(cluster_config)
    sims = {area: make_simulation(net["geometry"][area]) for area in ("A", "B")}
    stages = {
        area: sim.add_waypoint_stage(tuple(net["geometry"][area].representative_point().coords[0]), 0.2)
        for area, sim in sims.items()
    }
    import jupedsim as jps

    journeys = {area: sim.add_journey(jps.JourneyDescription([stages[area]])) for area, sim in sims.items()}
    preview = initialize_station(
        cluster_source,
        cluster_config,
        StationRequest(agent_count=100, profile_method="full_persona_v4"),
        preview_only=True,
    )
    for a in preview["agents"]:
        area = a["spawn"]["area"]
        sims[area].add_agent(parameters((a["spawn"]["x"], a["spawn"]["y"]), journeys[area], stages[area], a["desired_speed_mps"]))

    atomic_json(out_dir / "persona_source.json", cluster_source)
    atomic_json(out_dir / "scenario.json", cluster_config)

    ages = [int(a["persona"]["age"]) for a in agents]
    report = {
        "status": "prepared_not_run",
        "population_id": "100_stair_offset_30m_25",
        "offset_m": 30.0,
        "source_origin": "output/gaehwasan/populations/200_normal_evac/persona_source.json[:100]",
        "count": 100,
        "simulation_executed": False,
        "base_source_sha256": file_hash(base_source_path),
        "base_config_sha256": file_hash(base_config_path),
        "prepared_files": {
            "persona_source.json": file_hash(out_dir / "persona_source.json"),
            "scenario.json": file_hash(out_dir / "scenario.json"),
        },
        "spawn_summary": spawn_summary,
        "demographics": {
            "sex": dict(Counter(a["persona"]["sex"] for a in agents)),
            "age_mean": round(statistics.mean(ages), 2),
            "age_range": [min(ages), max(ages)],
            "familiarity": dict(Counter(a["mapping"]["familiarity"]["level"] for a in agents)),
        },
    }
    atomic_json(out_dir / "preparation.json", report)
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
