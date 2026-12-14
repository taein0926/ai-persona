# 개화산역 계단 입구 화재

`gaehwasan_stair_fire.json`은 기존 `gaehwasan.json`을 변경하지 않고 조합하는 추가 시나리오입니다. 2026-11-06 사용자 지정은 **처음부터 6호차 최대 화재, 50초에 계단 앞까지 확대, 전체 500초 계산**입니다.

| 화원 | 위치 XYWH(m) | 발생 | 최대 발열률 도달 | 최대 발열률 |
| --- | --- | --- | --- | --- |
| 6호차 | 116, 22, 2, 1 | 0초 | 0초 | 2MW |
| 승강장 접근부 | 117, 24, 2, 3 | 50초 | 80초 | 2MW |
| 북측 동쪽 계단 앞 | 117, 27, 2, 5 | 50초 | 80초 | 2MW |

`A_E` 입구는 (116.9312, 29.1005), 유효 폭은 4.04m입니다. 계단 앞 화원은 입구 동쪽에 접해 폭 전체를 가로지릅니다. **50초부터 신규 계단 진입을 차단**하며 먼저 진입한 사람의 상층 이동과 가스 노출 계산은 유지합니다. 차단 정보는 입구를 실제로 관측한 개인만 기억하고, 보지 못한 계단의 상태는 전달하지 않습니다. 화재를 끈 실행에는 차단을 적용하지 않습니다.

0초 최대 화원은 발열률을 처음부터 최대로 지정한다는 뜻이며 초기 연기·온도장은 기존과 같은 상온 상태입니다. 시작 전 화재의 연기 축적을 재현하지 않습니다. 화원별 2MW와 확대 후 30초 성장 시간, 계단 앞 가연물은 가정입니다. 계단·바닥 자체의 자연 착화나 재료 열분해에 따른 전파를 예측한 모델이 아닙니다. 기존과 같은 1m 격자·환기·연소 가정을 사용합니다. 지정 발열률과 시간 이력 방식은 [NIST FDS 사용자 안내서](https://pages.nist.gov/fds/manuals.html)의 HRRPUA·RAMP_Q에 해당합니다.

## 계산과 보존

최종 설정의 실행 폴더는 `output/fds/gaehwasan_stair_fire_20261106_peak50_500s/`입니다. 정상 완료 여부는 `gaehwasan.out`의 `FDS completed successfully`, 500초 자료 범위와 `validation.json`으로 확인합니다. 설정 수정 전에 중단한 두 600초 실행은 불완전 기록이며 완료 결과로 사용하지 않습니다.

새 실행은 반드시 사용하지 않은 폴더 이름으로 준비합니다. 다음 명령은 현재 최종 실행을 재실행하라는 뜻이 아니며 `새_실행명`을 바꿔 사용합니다.

```powershell
docker compose exec -T app python scripts/stair_fire_fds.py prepare --run-dir output/fds/새_실행명
docker compose --profile fds run --rm --no-deps -e OMP_NUM_THREADS=1 -v './output/fds/새_실행명/check:/work' fds-gaehwasan '/opt/fds/FDS-6.11.1_SMV-6.11.2_lnx/bin/intelmpi/bin/mpiexec -n 4 fds /work/gaehwasan.fds'
docker compose --profile fds run --rm --no-deps -e OMP_NUM_THREADS=1 -v './output/fds/새_실행명:/work' fds-gaehwasan '/opt/fds/FDS-6.11.1_SMV-6.11.2_lnx/bin/intelmpi/bin/mpiexec -n 4 fds /work/gaehwasan.fds > /work/console.log 2>&1'
docker compose --profile pyfds run --rm --no-deps --entrypoint python -v './:/app:ro' -v './output:/app/output' pyfds scripts/stair_fire_fds.py finish --run-dir output/fds/새_실행명
```

준비기는 지도·시나리오·FDS 입력·소스 사본과 해시를 보존하고 기존 실행 폴더를 거부합니다. 변환기는 완료되지 않은 계산과 이미 변환한 폴더를 거부합니다. 기존 개화산역 FDS·대피 결과·화면 선택·배포 묶음을 교체하지 않습니다.

대피 계산에서는 실행 폴더의 `scenario.json`과 해당 폴더에서 만든 `FireField(config, run/'derived', run/'gaehwasan.fds')`를 함께 사용하고, `station_dynamics.simulate(..., fire_field=field)`에 전달합니다. 다른 시나리오의 농도장은 해시 검사로 거부합니다. 대피 요청도 `duration_s=500`으로 설정하며 500초 이후를 마지막 프레임으로 연장하지 않습니다. FDS 계산 완료는 승객 대피 계산 완료와 별개입니다.
