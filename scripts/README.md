# 현재 도구

## 50명·100명·200명 사전 입력

`prepare_population_200.py`는 기존 100명 원본·초기값·배치·성향을 그대로 두고 NVIDIA Nemotron 원본에서 중복 없는 100명을 추가합니다. 원본 버전과 기존 인물 본문을 확인하고, 로컬 Gemma로 추가 인물의 반응·보행·친숙도 및 여섯 성향을 준비합니다. 원본 창 200명에서 확장한 표본이며 실제 개화산역 이용객의 대표 표본은 아닙니다.

```powershell
docker compose exec -T app python scripts/prepare_population_200.py
docker compose exec -T app python scripts/prepare_population_200.py --verify-only
```

`output/gaehwasan/populations/200/`에 원본 응답·추가 인물·200명 입력·시나리오·성향·해시·검증 기록을 저장합니다. 기존 100명 입력과 활성 결과는 덮어쓰지 않습니다. 50명·100명은 기존 입력의 앞부분, 200명은 준비한 확장 입력을 사용합니다. 확장 배치는 기존 100명 위치를 앞에 유지하고 A:B=4:1, 벽 이격 0.6m·사람 중심 간 최소 1.2m 조건으로 추가합니다.

API와 `run-gaehwasan --agent-count 200`은 준비 완료 및 원본·확장 파일 해시를 확인한 뒤 확장 입력을 선택합니다. 준비 명령은 물리 엔진에 인물을 배치하고 계단까지 경로가 존재하는지만 검사하며 `iterate()`를 금지합니다. 실제 대피·FDS 계산은 하지 않습니다. `--verify-only`는 새 LLM 추론도 금지하며 기존 성향 캐시를 확인합니다. 이후 대피 계산은 별도로 명시해서 실행해야 합니다.

### 보행·반응 분리 기준으로 200명 재분류

`reclassify_population_200.py`는 같은 NVIDIA 원문 200명을 `baseline_motion_response_v5` 기준으로 분류합니다. 보행은 혼잡 없는 통로의 신체적 이동 능력, 반응은 위험 인지부터 대피 시작까지로 구분합니다. 직업 이름이나 침착함을 보행 속도로 치환하지 않으며 등급별 인원 할당은 하지 않습니다. 연령에 따른 별도 수치 보정은 추가하지 않았습니다.

```powershell
docker compose exec -T app python scripts/reclassify_population_200.py
docker compose exec -T app python scripts/reclassify_population_200.py --verify-only
```

완료되면 기존 200명 보행·반응 분류와 추가 100명용 과거 분류 캐시를 교체·삭제합니다. 이전 개별 분류 사본은 만들지 않고 등급별 이전 집계만 남깁니다. NVIDIA 원문, 시작 위치, 기존 역사 친숙도와 독립적인 여섯 성향의 값, 기존 100명 원본 입력과 저장된 시뮬레이션 결과는 유지합니다. 모델이 함께 출력한 새 친숙도는 채택하지 않고 두 축만 교체했음을 입력에 기록합니다. 여섯 성향 파일에는 새 입력 해시만 연결합니다. 새 기본 분류는 50명·100명에서도 같은 200명의 앞부분을 사용하며 100명 이하의 지도 설정은 유지합니다. `baseline_motion_response_v5/`에는 새 정책·모델·입력 서명과 새 분류 캐시를 남겨 중단 후 이어갈 수 있습니다. 대피 시간 진행은 금지됩니다.


앱 소스는 `src`, 화면은 프로젝트 루트의 HTML·JavaScript·CSS, 회귀 검사는 `tests`에 있습니다.

- 실행 데이터 묶음: `runtime_data.py`의 pack·install·verify. 현재 결과와 원본의 해시를 검사합니다.
- 지도·초기 입력: `build_gaehwasan.py`, `measure_station_layout.py`, `prepare_station_connections.py`, `prepare_private_profiles.py`.
- 현재 FDS: `prepare_gas_fds.py`, `finish_gas_fds.py`, `activate_gas_fds.ps1`, `verify_fds_station.py`.
- 추가 계단 입구 화재 FDS: `stair_fire_fds.py`의 `prepare`·`finish`. `configs/scenarios/gaehwasan_stair_fire.json`을 기존 지도에 조합해 새 폴더에서 계산하며, 활성 결과는 교체하지 않습니다.
- 결과 감사: `audit_private_result.py`, `inspect_private_result.py`, `verify_movement_stalls.py`, `verify_connector_approaches.py`.
- 성향 비교 장면 추출: `extract_decision_scenes.py`. 저장된 판단에서 다섯 성향의 후보·대조 장면을 추출하며 추론이나 대피 계산을 실행하지 않습니다.
- 로컬 모델: `start_local_ollama.ps1`, `verify_local_ollama.ps1`. 벤치마크·새 실행 도구는 명시적으로 실행할 때만 계산합니다.
- 화면 검증: `verify_*.cjs`. 필요한 Playwright 환경에서 기능별로 실행합니다.
- 정적 배포: `build_pages.py`, `check_pages_security.py`. GitHub Actions에서 현재 runtime 묶음을 검증하여 내보냅니다.

과거 변경 전 코드와 삭제된 중간 결과에 의존하는 비교 도구, 가스 도입 전 FDS 처리 도구, 이전 분류·재계산 감사 도구 14개는 정리했습니다. 당시 최종 실행에서 보관한 소스 사본과 검증 기록은 `output/simulation_runs/20261103T120134`에 남아 있습니다.

시설 입구 장기 정체는 `python scripts/verify_connector_approaches.py <결과.json> --output <새 보고서.json>`으로 따로 검사할 수 있습니다. 모든 시설 진입점 0.75m 이내에서 30초 이상 위치 변화가 0.25m 이내인 보행·진입 대기를 기록하고, 종료까지 남아 있으면 종료 코드 1을 반환합니다. 정상 용량 대기·시야 차단·물리 교착의 원인을 자동 단정하지 않으며, 검토가 필요한 정체를 성공으로 보고하지 않기 위한 검사입니다. 원본 결과나 기존 보고서를 덮어쓰지 않습니다.

## 성향 비교 장면 추출

실행 중인 앱 컨테이너에서 다음 명령으로 기존 결과를 분석합니다. Python 표준 라이브러리만 사용하므로 로컬 Python에서도 같은 스크립트를 실행할 수 있습니다.

```powershell
docker compose exec -T app python scripts/extract_decision_scenes.py --input output/gaehwasan/results.json
```

결과는 새 `output/analysis/decision_scenes/<UTC 실행 시각>/`에 저장합니다. `--output-dir`로 새 디렉터리를 지정할 수 있으며 기존 디렉터리·활성 결과는 덮어쓰지 않습니다.

- `report.json`: 원본 파일·분석기 해시, 원본 실행 메타데이터, 추출 기준, 제외 사유, 성향별 후보·대조 수와 선정 장면 ID.
- `scenes.csv`: 성향별 후보·대조 목록, 선정 근거, 표본 선정 여부, 저장 당시 LLM 전략·코드 목표·실행 목표. 한 장면이 여러 성향에 해당하면 여러 행으로 표시합니다.
- `scenes.json`: 비교 가능한 전체 장면 인덱스와 관측 근거. 어느 기준에도 해당하지 않은 장면도 남깁니다.
- `samples.json`: 후속 비교에 사용할 선정 장면과 수정하지 않은 원본 판단·관측·기억·선택지·프로필. 원본 판단 인덱스는 0부터 시작합니다.

위험 회피는 경로별 위험 차이와 위험 노출 맥락을 구분하고, 혼잡 회피는 실제 관측 인원 차이, 대기 인내는 대기·정체와 가능한 행동, 탐색 적극성은 탐색 경계·미확인 경로, 타인 추종성은 본인이 연속 관측한 이동 흐름을 기준으로 추출합니다. 추월 적극성은 현재 의도적 추월 실행이 비활성화되어 직접 행동 비교 대상에서 제외합니다. 다른 판단에 간접 영향이 없다는 뜻은 아닙니다.

기본 표본은 성향별 후보·대조 각각 최대 10개입니다. 같은 그룹에서 한 사람당 최대 2개, 15초 이상 떨어진 장면을 고르며 먼저 여러 사람을 포함하고 같은 개인 수 조건에서는 경로 간 차이가 관측된 장면을 우선합니다. `--per-trait`, `--max-per-agent`, `--min-gap-s`로 변경합니다. `--flow-ttl-s`는 이동 흐름의 유효 시간을 정하는 분석 기준이며 기본 3초입니다. 해당 값은 저장 정책을 자동 복원한 값이 아니므로 다른 정책의 결과에는 맞춰 지정해야 합니다.

계단 내부·실행 제약·대체 규칙 응답·불완전 기록·중복 관측은 제외합니다. 경로가 하나여도 현재 목표에서 `wait`가 허용되면 대기 인내의 행동 비교 후보가 될 수 있습니다. 미관측·오래된 위험 및 인원 정보를 현재 안전·0명으로 취급하지 않습니다. 원본 정책·모델·응답은 보존하지만 현재 코드와의 호환성 또는 재현성을 검증하지는 않습니다.

이 결과는 실험 후보 선정이며 통계적 유의성 검증이 아닙니다. 별도 장면인 후보군과 대조군의 결과 차이를 성향 효과로 해석하면 안 됩니다. 후속 비교는 **같은 장면을 복제해 한 성향의 등급만 바꾸고** 새 응답으로 반복해야 합니다. LLM의 전략 선택과 코드의 경로 비용 변화는 따로 비교합니다. 선정은 실제 경로 변경 여부나 모델이 언급한 성향에 의존하지 않으며, 현재 결과에 어떤 상황이 부족한지도 그대로 드러나게 합니다.

## 선정 장면의 성향별 실제 판단 비교

`compare_decision_traits.py`는 `samples.json`의 `selected_for`에 지정된 성향을 한 번에 하나씩 낮음·보통·높음으로 변경합니다. 관측·기억·선택지·다른 성향은 그대로 보존하며 저장 당시 정책·모델 일치와 원래 목표 재현을 먼저 확인합니다.

```powershell
docker compose exec -T app python scripts/compare_decision_traits.py --input output/analysis/decision_scenes/20261104_initial/samples.json --output-dir output/analysis/trait_comparison/20261104_selected --rounds 2 --workers 2
```

현재 표본은 고유 장면 61개, 장면·성향 조합 90개입니다. 두 반복이면 540회 새 판단을 요청합니다. 응답 파일 캐시는 사용하지 않으며 각 요청에는 한 사람의 고정된 관측만 전달합니다. 온도 0·고정 시드는 기존 추론 설정을 유지합니다. 이는 실행 일관성 검사이며 독립적인 확률 표본을 생성하는 실험은 아닙니다. 잘못된 응답·요청 실패는 한 번 재시도하고 두 시도를 모두 보존하며, 대체 규칙으로 성공 처리하지 않습니다.

`trials/`는 각 조건·반복의 원본 응답과 검증 결과, `manifest.json`은 입력·코드·모델·설정 서명, `progress.json`은 진행 상태입니다. 중단 시 같은 명령에 `--resume`을 붙이면 완료된 호출 기록을 재사용해 나머지를 수행합니다. 완료 호출을 새 반복으로 세지 않으며 코드·입력·설정이 달라지면 재개를 거부합니다.

완료 후 `comparisons.csv`와 `report.json`에 다음을 구분합니다.

- 이동 목표 변화: 세 등급의 `resolve_private` 목표가 다름. LLM 전략 변화 여부도 별도 기록.
- 전략 변화·목표 동일: LLM 전략은 다르지만 계산된 목표는 같음.
- 이동 의도·참조 근거만 변화: 전략·목표는 같고 `wait` 등의 의도 또는 기억·관측 참조가 다름.
- 동일: 전략·이동 의도·참조 근거·목표가 같음. 참조 배열의 순서만 다른 경우는 동일 처리.
- 반복 변동: 같은 등급을 반복했을 때 전략·이동 의도·목표가 바뀌는지 별도 표시. 반복별 범주가 달라지면 전체 범주는 `variable`로 기록.

CSV의 ‘성향 비용 보통 고정 목표’는 LLM 선택만 바꿔 계산한 진단 결과입니다. ‘원본 LLM 선택 고정 목표’는 저장 당시 선택을 고정하고 성향 비용만 바꾼 진단 결과입니다. 두 효과는 상호작용할 수 있으므로 합산하지 않습니다. **계산된 이동 목표는 물리 엔진의 실제 이동이나 화면 궤적을 재실행한 결과가 아닙니다.** 원본의 코드 목표·실행 목표는 보고서에 따로 보존합니다.

완료 결과를 성향·후보/대조·변화 종류별로 찾아볼 수 있는 HTML 보고서로 생성하려면 다음을 실행합니다. 외부 서버나 라이브러리가 필요 없으며 JSON·CSV와 같은 디렉터리에 저장합니다.

```powershell
docker compose exec -T app python scripts/render_trait_comparison.py --input output/analysis/trait_comparison/20261104_selected/report.json --output output/analysis/trait_comparison/20261104_selected/comparison.html
```

HTML의 요약은 사용자가 확인하려는 **전략·목표 차이**를 중심으로 집계합니다. JSON의 `category`는 이동 의도·참조 근거만 달라지는 경우까지 나누므로 HTML과 범주 수가 다를 수 있습니다. 상세 표에는 각 반복·등급의 전략·이동 의도·목표와 비용 분리 진단을 함께 표시합니다.

## 경험 전략 편향 진단

`diagnose_strategy_bias.py`는 기존 장면의 입력·출력 스키마·프롬프트를 조건별로 바꿔 원인을 조사하는 도구입니다. 운영 프롬프트나 정책은 수정하지 않습니다. `--output-dir`에는 새 디렉터리를 지정하며 각 요청의 실제 입력·프롬프트·스키마·원본 응답·모델 메타데이터와 진단기 소스를 보존합니다. `--variants`로 선택지 순서 반전, 기억 제거, 막힌 기억만 경험 전략에 허용, 의미 조건 문장 추가, 단독 출력 예시 제거 등을 선택합니다. `explicit_risk_control`은 모델이 다른 전략을 출력할 수 있는지 확인하기 위해 답을 지정하는 통제 시험이며 성향 반영의 증거로 사용하지 않습니다.

2026-11-04의 75회 추가 진단은 `output/analysis/strategy_diagnosis/20261104_*/`에 저장했습니다. `summarize_strategy_diagnosis.py`는 원본 1,058개 판단·540개 비교 응답·추가 진단 자료를 읽고 원본 해시, 성향 전달, 단독 예시 변경 시 입력·허용 응답 집합의 동일성, 성향별 추가 비교에서 다른 입력의 동일성을 검사합니다. 결과는 `output/analysis/strategy_diagnosis/diagnosis_report.json`입니다. 추가 성향 민감도 검사는 성향당 한 장면의 낮음·높음 두 반복이므로 전체 표본의 개선 효과나 실제 사람 행동의 타당성을 입증하지 않습니다.

## 수정 전후의 동일 표본 비교

현재 운영 판단은 `private_decision_v3_blocked_memory`입니다. 과거 진단의 단독 출력 예시가 사라졌으므로 `diagnose_strategy_bias.py`는 해당 예시를 전제로 한 조건을 현재 정책에서 그대로 재실행하는 것을 거부합니다.

전체 대피를 다시 계산하려면 `recompute_decision_revision.py --baseline output/simulation_runs/20261103T120134 --output-dir output/simulation_runs/<새 UTC 실행 시각>`을 앱 컨테이너에서 실행합니다. 새 폴더만 허용하며 초기 인물·성향·시작 위치·시드·화재 자료와 모델을 확인하고, 소스를 복사한 뒤 전용 빈 판단 캐시로 계산합니다. `progress.json`은 진행 상태, `report.json`은 완료 및 보존 검사, `comparison.json`은 전략 분포와 사람별 실제 궤적·출구·대피 시간 비교입니다. 기존 활성 결과와 화면 선택은 변경하지 않습니다. 기준 실행 이후 의도적 추월 제거도 있었으므로 이 전체 실행 비교를 프롬프트 수정만의 효과로 해석하지 않습니다.

`prepare_trait_revision_cases.py`와 `run_trait_revision_comparison.py`는 2026-11-04 비교를 위한 도구입니다. 경로는 `output/analysis/trait_revision/20261104/`로 고정되어 있으며, 수정 전 `private_decisions_before.py`·`private_strategy_before.py`·`private_agents_before.py`를 보존합니다. 표본은 `cases.json`에 한 번 확정한 뒤 덮어쓰지 않습니다. 기록 장면 선정은 관측 대비와 성향별 상대 비용 변화량을 사용하고, 실제 목표 변경 여부나 새 LLM 결과는 사용하지 않습니다. 이 목적 표집은 전체 모집단의 변화율을 추정하기 위한 표본이 아닙니다.

```powershell
docker compose exec -T app python scripts/run_trait_revision_comparison.py
```

27개 장면에서 수정 전후 각각 세 등급을 두 번 요청합니다. 응답 파일 캐시는 사용하지 않으며, 중단 후 같은 명령은 실행 서명이 일치할 때 완료 호출을 유지하고 남은 호출만 수행합니다. 호출별 입력 해시·스키마·유효 막힘 기억·원본 응답·검증 결과를 저장합니다. 원본 관측은 `cases.json`에 있으므로 각 조건의 정확한 입력을 재구성할 수 있습니다.

결과는 `comparison/report.json`, `comparison/comparison.csv`, `comparison/comparison.html`입니다. 기존 실행 장면과 합성 통제 장면을 분리하고 ‘전략만 변화 / 목표만 변화 / 둘 다 변화 / 전략·목표 동일’을 구분합니다. 이동 의도·참조 근거 차이와 반복 일관성도 별도로 저장합니다. ‘비용 보통 고정 목표’는 모델 선택만 변동시킨 계산이고, ‘선택 보통 고정 목표’는 해당 반복의 보통 등급 모델 선택을 고정한 계산입니다. 두 효과를 합산하지 않습니다.
