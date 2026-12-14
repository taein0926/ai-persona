"""경험 전략 편향의 입력·출력 형식 가설을 실제 로컬 추론으로 검사한다. 운영 코드는 변경하지 않는다."""
from copy import deepcopy
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
from pathlib import Path
import hashlib

from persona_evac.llm.private_decisions import PROMPT, project_private, private_schema, validate_private
from persona_evac.llm.ollama import LocalOllama, atomic_json

SCENES = ["D000000", "D000001", "D000048", "D000170", "D000202"]
VARIANTS = ["baseline", "reverse_enum", "no_memory", "blocked_only_enum", "memory_semantics_prompt", "plain_experience", "explicit_risk_control", "no_experience_example", "balanced_examples"]
MEMORY_LINE = "성향 전략은 해당 성향에 자동 연결된다. 기억 중심이면 priority=experience:M번호를 선택한다. 추가 기억과 관측은 실제 M/O번호만 선택한다."


def prepare(observation, variant):
    o = deepcopy(observation)
    prompt = PROMPT
    if variant == "no_memory":
        o["memory"] = []
    schema = private_schema([o])
    props = schema["properties"][str(o["agent_id"])]["properties"]
    if variant == "reverse_enum":
        props["priority"]["enum"].reverse()
    elif variant == "blocked_only_enum":
        blocked = {"experience:" + m["id"] for m in o["memory"] if m["result"] == "still_blocked"}
        props["priority"]["enum"] = [p for p in props["priority"]["enum"] if not p.startswith("experience:") or p in blocked]
    elif variant == "memory_semantics_prompt":
        prompt += "\nexperience는 result=still_blocked인 기억을 재검토할 때만 선택한다. advanced, reached_next_floor, little_progress 기록이 있다는 사실만으로 경험 전략을 선택하지 않는다. 그 외에는 관측 상황과 성향에 적합한 다른 전략을 선택한다."
    elif variant == "plain_experience":
        props["priority"]["enum"] = [p for p in props["priority"]["enum"] if not p.startswith("experience:")] + (["experience"] if o["memory"] else [])
        prompt = prompt.replace(MEMORY_LINE, "성향 전략은 해당 성향에 자동 연결된다. 기억 중심이면 priority=experience를 선택하고 memory에 실제 M번호를 넣는다. 추가 기억과 관측은 실제 M/O번호만 선택한다.")
    elif variant == "explicit_risk_control":
        prompt += "\n출력 경로 점검용 통제 요청이다. 이번에는 다른 전략을 선택하지 말고 priority를 정확히 risk로 출력한다. memory와 observations는 빈 배열, movement는 continue로 출력한다."
    elif variant == "no_experience_example":
        prompt = prompt.replace(MEMORY_LINE, "성향 전략은 해당 성향에 자동 연결된다. priority에는 출력 스키마가 허용한 전략명을 선택한다. memory와 observations에는 본인이 실제 가진 M/O번호만 선택한다.")
    elif variant == "balanced_examples":
        prompt = prompt.replace(MEMORY_LINE, "성향 전략은 해당 성향에 자동 연결된다. priority 후보의 표기는 crowding, patience, risk, explore, follow, time, environment이며 기억을 근거로 삼으면 experience:M번호이다. 후보 중 하나를 현재 관측·기억·성향에 따라 선택한다. 추가 기억과 관측은 실제 M/O번호만 선택한다.")
    return o, prompt, schema


def run(sample, variant, repeat, root, trait=None, level=None):
    suffix = f"__{trait}_{level}" if trait else ""
    path = root / f"{sample['scene_id']}__{variant}__r{repeat}{suffix}.json"
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    o, prompt, schema = prepare(sample["original_decision"]["observation"], variant)
    if trait:
        o["profile"]["traits"][trait]["level"] = level
    body = [project_private(o)]
    result = {"scene_id": sample["scene_id"], "variant": variant, "repeat": repeat,
              "trait": trait, "level": level, "diagnostic_only": True, "input": body, "prompt": prompt, "schema": schema}
    local = LocalOllama()
    local.settings["num_ctx"] = 4096
    try:
        raw, meta = local.generate(prompt, body, schema, 768)
        result.update(raw_response=raw, metrics=meta)
        result["validated_choice"] = validate_private(raw, [o])[0]
        result["status"] = "success"
    except Exception as exc:
        result.update(status="failed", error=f"{type(exc).__name__}: {exc}")
    finally:
        local.client.close()
    atomic_json(path, result)
    print(f"진단 {sample['scene_id']} · {variant} · 반복 {repeat}: {result.get('raw_response', result.get('error'))}", flush=True)
    return result


def main():
    parser = argparse.ArgumentParser(description="실제 관측 장면에서 경험 전략 편향의 원인을 진단합니다.")
    parser.add_argument("--input", type=Path, default=Path("output/analysis/decision_scenes/20261104_initial/samples.json"))
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--variants", nargs="+", choices=VARIANTS, default=VARIANTS)
    parser.add_argument("--scenes", nargs="+", default=SCENES)
    parser.add_argument("--rounds", type=int, default=1)
    parser.add_argument("--trait", choices=["risk_avoidance", "crowd_avoidance", "waiting_patience", "exploration", "social_following"])
    parser.add_argument("--levels", nargs="+", choices=["low", "normal", "high"], default=["low", "high"])
    args = parser.parse_args()
    if MEMORY_LINE not in PROMPT and any(v in {'plain_experience', 'no_experience_example', 'balanced_examples'} for v in args.variants):
        parser.error('현재 정책에는 과거의 경험 전략 출력 예시가 없습니다. 과거 진단 조건을 현재 정책에 그대로 재실행할 수 없습니다. 수정 전후 비교 도구를 사용하세요.')
    args.output_dir.mkdir(parents=True, exist_ok=False)
    data = json.loads(args.input.read_text(encoding="utf-8"))
    samples = {s["scene_id"]: s for s in data["samples"]}
    atomic_json(args.output_dir / "manifest.json", {"sample_sha256": hashlib.sha256(args.input.read_bytes()).hexdigest(),
        "script_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(), "variants": args.variants,
        "scenes": args.scenes, "rounds": args.rounds, "trait": args.trait, "levels": args.levels if args.trait else None,
        "note": "관측 장면을 이용한 진단용 조건 변경이며 운영 정책·활성 결과에는 반영하지 않음."})
    (args.output_dir / "diagnostic_source.py").write_bytes(Path(__file__).read_bytes())
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(run, samples[sid], variant, repeat, args.output_dir, args.trait, level)
                   for repeat in range(1, args.rounds + 1) for sid in args.scenes for variant in args.variants
                   for level in (args.levels if args.trait else [None])]
        rows = [f.result() for f in as_completed(futures)]
    atomic_json(args.output_dir / "results.json", {"rows": rows})


if __name__ == "__main__":
    main()
