"""문헌 기반 연령·성별·체력 등급별 비상 대피 주행/보행 속도 해석기."""
from __future__ import annotations

import json
import math
import random
from functools import lru_cache
from pathlib import Path

from persona_evac.agent_policy import ROOT
from persona_evac.hashing import stable_seed

SPEED_PROFILE_PATH = ROOT / "configs/agents/evacuation_speed_profile_v1.json"


@lru_cache(maxsize=4)
def load_speed_profile(path: Path = SPEED_PROFILE_PATH) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def speed_age_band(age: int) -> str:
    if age < 30:
        return "20-29"
    if age < 40:
        return "30-39"
    if age < 50:
        return "40-49"
    if age < 60:
        return "50-59"
    if age < 70:
        return "60-69"
    if age < 80:
        return "70-79"
    return "80+"


def resolve_evacuation_speed(
    *,
    persona_uuid: str,
    age: int,
    sex: str,
    speed_tendency: str,
    master_seed: int = 20260916,
    profile_path: Path = SPEED_PROFILE_PATH,
) -> dict:
    """연령·성별 문헌 기준표와 LLM 체력 등급으로 결정론적 대피 이동속도를 산출한다."""
    spec = load_speed_profile(profile_path)
    band = speed_age_band(int(age))
    band_table = spec["age_sex_normal_speed_mps"][band]
    if sex in band_table:
        base = float(band_table[sex])
    else:
        base = sum(float(v) for v in band_table.values()) / len(band_table)
    mult = float(spec["tendency_multipliers"][speed_tendency])
    mean_target = base * mult
    var = spec["individual_variation"]
    seed = stable_seed(master_seed, persona_uuid, spec["version"], band, sex, speed_tendency)
    rng = random.Random(seed)
    z = max(-float(var["clamp_z"]), min(float(var["clamp_z"]), rng.gauss(0.0, 1.0)))
    raw = mean_target * (1.0 + float(var["sigma_ratio"]) * z)
    clamped = max(float(var["min_speed_mps"]), min(float(var["max_speed_mps"]), raw))
    if not math.isfinite(clamped):
        raise ValueError("계산된 대피 이동속도가 유효하지 않습니다.")
    return {
        "speed_model_version": spec["version"],
        "age_band": band,
        "sex": sex,
        "speed_tendency": speed_tendency,
        "base_age_sex_mps": round(base, 4),
        "tendency_multiplier": mult,
        "desired_speed_mps": round(clamped, 4),
    }
