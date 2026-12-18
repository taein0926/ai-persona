"""정규분포 연령(μ=48, σ=15.5)·균형 성비(남녀 100:100) 200명 페르소나와 대피 주행속도(evacuation_speed_v1)를 준비한다."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
import math
from pathlib import Path
import random
import statistics
from urllib.request import Request, urlopen

from persona_evac.empirical import EmpiricalResolver, load_empirical_records
from persona_evac.empirical.evacuation_speed import resolve_evacuation_speed
from persona_evac.hashing import canonical_json, sha256_file, sha256_value, stable_seed
from persona_evac.llm import OllamaProvider
from persona_evac.llm.baseline_profile import POLICY as BASELINE_POLICY
from persona_evac.llm.ollama import atomic_json
from persona_evac.persona.experimental_profile import ExperimentalProfiles
from persona_evac.persona.population_inputs import extend_spawn_points, file_hash
from persona_evac.persona.station_population import CONTEXT
from persona_evac.schemas import PersonaProfile, SocialMode

ROOT = Path(__file__).resolve().parents[1]
AGE_BANDS = [
    ("20-29", 20, 29),
    ("30-39", 30, 39),
    ("40-49", 40, 49),
    ("50-59", 50, 59),
    ("60-69", 60, 69),
    ("70-79", 70, 79),
    ("80-89", 80, 89),
]


def _norm_cdf(x: float, mu: float, sigma: float) -> float:
    return 0.5 * (1.0 + math.erf((x - mu) / (sigma * math.sqrt(2.0))))


def normal_age_quotas(per_sex: int = 100, mu: float = 48.0, sigma: float = 15.5) -> dict[str, int]:
    """절단 정규분포(20~89세) 확률밀도에 비례해 연령대별 목표 인원을 산출한다."""
    low_cdf = _norm_cdf(20.0, mu, sigma)
    high_cdf = _norm_cdf(90.0, mu, sigma)
    span = high_cdf - low_cdf
    weights = {
        label: (_norm_cdf(hi + 1.0, mu, sigma) - _norm_cdf(lo, mu, sigma)) / span
        for label, lo, hi in AGE_BANDS
    }
    quotas = {label: int(per_sex * w) for label, w in weights.items()}
    remainders = sorted(
        ((per_sex * weights[label] - quotas[label], label) for label, _, _ in AGE_BANDS),
        reverse=True,
    )
    remaining = per_sex - sum(quotas.values())
    for _, label in remainders[:remaining]:
        quotas[label] += 1
    return quotas


def age_band_for(age: int) -> str | None:
    for label, lo, hi in AGE_BANDS:
        if lo <= age <= hi:
            return label
    return None


def get_json(url: str) -> dict:
    with urlopen(Request(url, headers={"User-Agent": "persona-evac-normal-200/1"}), timeout=60) as response:
        return json.load(response)


def fetch_normal_200(directory: Path, base: dict, seed: int = 20261216) -> tuple[Path, dict]:
    snapshot = directory / "nemotron_personas_200_normal.jsonl"
    meta_path = snapshot.with_suffix(".metadata.json")
    metadata = base["provenance"]["snapshot"]
    revision = metadata["revision"]
    if snapshot.exists() and meta_path.exists():
        stored = json.loads(meta_path.read_text(encoding="utf-8"))
        rows = [PersonaProfile.model_validate(json.loads(line)).model_dump(mode="json")
                for line in snapshot.read_text(encoding="utf-8").splitlines() if line]
        if stored["revision"] == revision and stored["records_hash"] == sha256_value(rows) and len(rows) == 200:
            return snapshot, stored

    meta_url = "https://huggingface.co/api/datasets/nvidia/Nemotron-Personas-Korea"
    if get_json(meta_url)["sha"] != revision:
        raise ValueError("공개 원본 버전이 변경됐습니다. 고정 버전 원본을 확보해야 합니다.")

    quotas = normal_age_quotas(per_sex=100, mu=48.0, sigma=15.5)
    buckets: dict[tuple[str, str], list[dict]] = defaultdict(list)
    seen_uuids: set[str] = set()
    pages: list[str] = []
    offset = 0
    max_scan = 3000

    def satisfied() -> bool:
        return all(
            len(buckets[(sex, band)]) >= quotas[band] * 2
            for sex in ("남자", "여자")
            for band, _, _ in AGE_BANDS
        )

    while offset < max_scan and not (offset >= 1500 and satisfied()):
        page_path = directory / "source_pages" / f"{offset:04d}.json"
        url = metadata["rows_endpoint"] + f"&offset={offset}&length=100"
        if page_path.exists():
            payload = json.loads(page_path.read_text(encoding="utf-8"))
        else:
            payload = get_json(url)
            atomic_json(page_path, payload)
        rows = payload["rows"]
        if not rows:
            break
        if payload.get("truncated") or any(item.get("truncated_cells") for item in rows):
            raise ValueError("공개 원문이 잘렸습니다. 불완전한 원문은 사용하지 않습니다.")
        for item in rows:
            record = PersonaProfile.model_validate(item["row"]).model_dump(mode="json")
            if record["uuid"] in seen_uuids:
                continue
            seen_uuids.add(record["uuid"])
            band = age_band_for(record["age"])
            if band and record["sex"] in ("남자", "여자"):
                buckets[(record["sex"], band)].append(record)
        pages.append(url)
        offset += len(rows)

    selected: list[dict] = []
    for sex in ("남자", "여자"):
        for band, _, _ in AGE_BANDS:
            need = quotas[band]
            pool = sorted(buckets[(sex, band)], key=lambda p: sha256_value(p["uuid"]))
            if len(pool) < need:
                raise ValueError(f"{sex} {band} 연령대 후보 부족: {len(pool)} < {need}")
            rng = random.Random(stable_seed(seed, revision, "normal-200", sex, band))
            selected.extend(rng.sample(pool, need))

    # 시작 좌표 A/B 배치가 연령·성별 순서에 편향되지 않도록 시드 셔플
    random.Random(stable_seed(seed, revision, "normal-200-order")).shuffle(selected)
    assert len(selected) == len({p["uuid"] for p in selected}) == 200

    snapshot.write_text("\n".join(canonical_json(p) for p in selected) + "\n", encoding="utf-8")
    ages = [p["age"] for p in selected]
    meta_out = {
        "dataset": metadata["dataset"],
        "revision": revision,
        "count": 200,
        "selection_seed": seed,
        "source_window": [0, offset],
        "candidate_count": len(seen_uuids),
        "pages": pages,
        "records_hash": sha256_value(selected),
        "sampling": "성별 50:50(남 100·여 100) × 연령 20~89세 절단 정규분포(μ=48.0, σ=15.5) 층화 비복원 추출",
        "normal_distribution_params": {"mu": 48.0, "sigma": 15.5, "min_age": 20, "max_age": 89, "per_sex_quotas": quotas},
        "observed_summary": {
            "sex": dict(Counter(p["sex"] for p in selected)),
            "age_mean": round(statistics.mean(ages), 2),
            "age_stdev": round(statistics.stdev(ages), 2),
            "age_bands": dict(Counter(age_band_for(p["age"]) for p in selected)),
        },
    }
    atomic_json(meta_path, meta_out)
    return snapshot, meta_out


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--population-id", default="200_normal_evac")
    parser.add_argument("--profile-method", default="full_persona_v4")
    parser.add_argument("--reuse-baseline", action="store_true")
    parser.add_argument("--verify-only", action="store_true")
    args = parser.parse_args()

    import jupedsim as jps
    def forbidden(*a, **kw): raise RuntimeError("사전 준비 중 대피 시간 진행은 금지됩니다.")
    jps.Simulation.iterate = forbidden

    base_source_path = ROOT / "output/gaehwasan/persona_source.json"
    base_config_path = ROOT / "configs/scenarios/gaehwasan.json"
    base = json.loads(base_source_path.read_bytes())
    config = json.loads(base_config_path.read_bytes())
    directory = ROOT / "output/gaehwasan/populations" / args.population_id
    directory.mkdir(parents=True, exist_ok=True)

    snapshot, snap_meta = fetch_normal_200(directory, base)
    print(json.dumps({"status": "페르소나 추출 완료", "summary": snap_meta["observed_summary"]}, ensure_ascii=False), flush=True)

    personas = [PersonaProfile.model_validate(json.loads(line))
                for line in snapshot.read_text(encoding="utf-8").splitlines() if line]
    empirical_path = ROOT / "data/processed/julich_features.csv"
    empirical_records = load_empirical_records(empirical_path)
    resolver = EmpiricalResolver(empirical_records, int(snap_meta["selection_seed"]))

    existing_source_path = directory / "persona_source.json"
    if args.reuse_baseline and existing_source_path.exists():
        persona_source = json.loads(existing_source_path.read_text(encoding="utf-8"))
        agents = persona_source["variants"]["C"]
        if [a["persona"]["uuid"] for a in agents] != [p.uuid for p in personas]:
            raise ValueError("기존 persona_source.json의 UUID 순서가 스냅샷과 다릅니다.")
        print(json.dumps({"reused_baseline": len(agents)}, ensure_ascii=False), flush=True)
    else:
        def _map_one(item):
            slot, profile = item
            local_provider = OllamaProvider(cache_dir=directory / "mapping_cache/ollama")
            try:
                mapping = local_provider.map(profile, CONTEXT)
                return slot, profile, mapping, local_provider.model, getattr(local_provider.local, "digest", None), getattr(local_provider, "settings", {})
            finally:
                if getattr(local_provider, "local", None):
                    local_provider.local.client.close()

        mapped_rows = []
        with ThreadPoolExecutor(max_workers=2) as pool:
            for res in pool.map(_map_one, enumerate(personas)):
                mapped_rows.append(res)
                if len(mapped_rows) % 20 == 0 or len(mapped_rows) == len(personas):
                    print(json.dumps({"mapped_baseline": len(mapped_rows), "total": len(personas)}, ensure_ascii=False), flush=True)

        provider_model = mapped_rows[0][3]
        provider_settings = mapped_rows[0][5]
        agents = []
        for slot, profile, mapping, model_name, model_digest, _ in mapped_rows:
            raw = profile.model_dump(mode="json")
            input_fields = [k for k in raw if k != "uuid"]
            empirical = resolver.resolve(
                persona_uuid=profile.uuid, variant="C", treatment=SocialMode.INDIVIDUAL,
                response=mapping.response_tendency, speed=mapping.speed_tendency,
            )
            speed_info = resolve_evacuation_speed(
                persona_uuid=profile.uuid,
                age=profile.age,
                sex=profile.sex,
                speed_tendency=mapping.speed_tendency.value,
                master_seed=int(snap_meta["selection_seed"]),
            )
            provenance = {
                "persona": {
                    "source_kind": "nemotron", "source_ref": snap_meta["dataset"],
                    "record_id": profile.uuid, "artifact_hash": sha256_value(raw),
                    "method": snap_meta["sampling"], "version": snap_meta["revision"],
                },
                "mapping": {
                    "source_kind": "llm", "source_ref": model_name, "record_id": profile.uuid,
                    "model_digest": model_digest,
                    "policy": BASELINE_POLICY, "input_fields": input_fields,
                    "input_hash": sha256_value(profile.model_dump(mode="json", exclude={"uuid"})),
                    "artifact_hash": sha256_value(mapping.model_dump(mode="json")),
                },
                "empirical": {
                    "source_kind": "empirical_plus_evacuation_speed_v1",
                    "response_source_ref": str(empirical_path.relative_to(ROOT)),
                    "response_record_id": empirical.response_record_id,
                    "speed_model": speed_info,
                },
            }
            agents.append({
                "agent_slot": slot,
                "agent_id": slot + 1,
                "persona": raw,
                "mapping": mapping.model_dump(mode="json"),
                "mapping_source": "ollama",
                "scenario_context": {"role": "visitor", "social_mode": "individual", "familiarity": "discovery"},
                "empirical": {**empirical.model_dump(mode="json"), "desired_speed_mps": speed_info["desired_speed_mps"], "speed_model": speed_info},
                "provenance": provenance,
                "pre_movement_s": empirical.response_time_s,
                "desired_speed_mps": speed_info["desired_speed_mps"],
            })

        persona_source = {
            "schema_version": "station-personas-2",
            "experiment_id": f"station-normal-evac-{args.population_id}",
            "backend": "nemotron_gemma_evacuation_speed_v1",
            "variants": {"C": agents},
            "assignment_manifest_hash": sha256_value([p.uuid for p in personas]),
            "provenance": {
                "snapshot": snap_meta,
                "snapshot_path": str(snapshot.relative_to(ROOT)),
                "snapshot_sha256": file_hash(snapshot),
                "empirical_source_hash": sha256_file(empirical_path),
                "provider": "ollama",
                "model": provider_model,
                "mapping_context": CONTEXT,
                "mapping_settings": provider_settings,
            },
        }
        atomic_json(existing_source_path, persona_source)

    extended_config = extend_spawn_points(config, count=200)
    atomic_json(directory / "scenario.json", extended_config)

    from prepare_population_200 import validate_placement
    placement = validate_placement(persona_source, extended_config)

    values = {}
    ep = ExperimentalProfiles(ROOT / "output/gaehwasan/private_profile_cache", method=args.profile_method)
    for idx, agent in enumerate(agents, 1):
        res = ep.prepare([agent], cache_only=args.verify_only)
        prof = res[agent["agent_id"]]
        values[agent["agent_id"]] = prof
        agent["experimental_profile"] = prof
        if idx % 10 == 0 or idx == len(agents):
            print(json.dumps({"prepared_traits": idx, "total": len(agents)}, ensure_ascii=False), flush=True)
    if getattr(ep, "local", None):
        ep.local.client.close()
    profiles = ep
    atomic_json(directory / "persona_source.json", persona_source)
    profile_path = directory / "profile_preparations" / args.profile_method / profiles.version / "profiles.json"
    atomic_json(profile_path, {
        "classification_method": args.profile_method,
        "version": profiles.version,
        "source_sha256": file_hash(directory / "persona_source.json"),
        "profiles": [{"agent_id": aid, "profile": p} for aid, p in values.items()],
    })

    trait_dist = {
        t: dict(Counter(p["traits"][t]["level"] for p in values.values()))
        for t in next(iter(values.values()))["traits"]
    }
    speed_stats = {
        sx: round(statistics.mean(a["desired_speed_mps"] for a in agents if a["persona"]["sex"] == sx), 3)
        for sx in ("남자", "여자")
    }
    prepared = [
        "persona_source.json", "scenario.json",
        snapshot.name, meta_name := snapshot.with_suffix(".metadata.json").name,
        str(profile_path.relative_to(directory)),
    ]
    report = {
        "status": "prepared_not_run",
        "population_id": args.population_id,
        "count": 200,
        "mapping_policy": BASELINE_POLICY,
        "profile_method": args.profile_method,
        "profile_version": profiles.version,
        "simulation_executed": False,
        "base_source_sha256": file_hash(base_source_path),
        "base_config_sha256": file_hash(base_config_path),
        "prepared_files": {name: file_hash(directory / name) for name in prepared},
        "placement": placement,
        "age_sex_summary": snap_meta["observed_summary"],
        "speed_mean_by_sex": speed_stats,
        "trait_distribution": trait_dist,
    }
    atomic_json(directory / "preparation.json", report)
    print(json.dumps({
        "status": "준비 완료",
        "age_sex_summary": snap_meta["observed_summary"],
        "speed_mean_by_sex": speed_stats,
        "trait_distribution": trait_dist,
    }, ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    main()
