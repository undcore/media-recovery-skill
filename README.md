# Media Recovery

**디스크를 99% 복제했다면, 내가 찾는 사진도 온전히 복제됐을까?**

이 저장소는 데이터 손실 상황에서 먼저 할 일과 멈춰야 할 일을 정하고, 복구 결과를 증거별로 확인하는 한국어 에이전트 스킬이다. Python 분석 도구는 별도 패키지 설치 없이 로컬 사본을 읽는다. 디스크 복제, 파일 시스템 수리, 파일 추출은 수행하지 않는다.

## 1분 실험

저장소 루트에서 Python 3.10 이상으로 두 합성 맵에 같은 관심 구간을 대입한다.

```sh
python -B .agents/skills/media-recovery/scripts/triage.py map examples/early.map --ranges examples/targets.json
python -B .agents/skills/media-recovery/scripts/triage.py map examples/late.map --ranges examples/targets.json
```

| 맵 | 완료율 | 세 대상 중 전 구간 완료 | 미완료 구간과 겹침 |
|---|---:|---:|---:|
| early.map | 99% | 1 | 2 |
| late.map | 99% | 3 | 0 |

차이는 512바이트짜리 미복제 구간의 위치다. 실제로 활용하려면 파일의 저장 구간과 맵의 좌표 기준을 알아야 한다. 파일 이름만으로 위치를 추측하지 않는다. 전 구간이 완료로 표시돼도 내용이 유효한지는 별도로 확인한다.

## 스킬 사용

이 저장소를 프로젝트로 열고 [스킬 지침](.agents/skills/media-recovery/SKILL.md)을 사용한다. 기존 프로젝트에서는 `.agents/skills/media-recovery` 폴더를 같은 상대 위치에 복사한다. 같은 이름의 스킬이 이미 있다면 기존 설정을 먼저 비교한다.

- `$media-recovery 카메라에서 SD 카드 사진을 지웠어. 촬영은 멈췄고 가져온 사진이 일부 있어. 어디부터 확인할까?`
- `$media-recovery USB를 포맷하라는 창이 떴어. 폴더 이름을 최대한 살리는 절차를 정리해 줘.`
- `$media-recovery 공유 문서를 덮어썼는데 동료가 이후에 수정했어. 다른 변경은 유지하고 싶어.`
- `$media-recovery examples/events.txt 에서 재시작을 고려해 마지막 집계와 종료 상태를 구분해 줘.`

[12가지 상황별 판단표](.agents/skills/media-recovery/references/decisions.md)에서 물리 고장, RAID, 잠긴 볼륨, 삭제, 포맷, 동기화, 조각난 영상 등의 경계를 확인할 수 있다. 상황 판단은 에이전트가 담당한다. 도구가 장치 고장을 자동 진단하지 않는다.

## 에이전트 없이 실행

```sh
python -B .agents/skills/media-recovery/scripts/triage.py log examples/events.txt
python -B .agents/skills/media-recovery/scripts/triage.py inventory examples
python -B -m unittest discover -s tests -v
```

| 기능 | 필요한 자료 | 결과 |
|---|---|---|
| map | GNU ddrescue 맵 또는 지원하는 요약 JSON | 상태별 바이트와 맵 기준 완료율 |
| map --ranges | 텍스트 맵과 대상별 절대 바이트 구간 | 전 구간 완료, 미완료와 겹침, 범위 밖 건수 |
| log | 지정된 한국어 추출 로그 형식 | 마지막 수치, 새 세션 여부, 오류·재연결 횟수 |
| inventory | 복구한 파일의 별도 사본 폴더 | 파일 수, 논리 용량, 빈 파일과 누락 단서 |
| inventory --headers | 내용 확인이 허용된 사본 | 앞 64KiB의 형식 서명과 확장자 조합 |

[입력 규격과 한계](.agents/skills/media-recovery/references/analysis.md)와 [검증 결과](VALIDATION.md)를 참고한다.

## 개인정보와 배포

예제는 전부 합성 자료다. 개인 기록은 저장소 밖에 두고 분석한다. 도구는 입력에 쓰거나 네트워크로 전송하지 않으며 경로, 임의 확장자, 로그 원문을 결과에 싣지 않는다. 셸 기록, 에이전트 대화, 파일 크기 조합만으로도 정보가 드러날 수 있다. 민감한 경우 독립 실행 후 요약만 공유한다.

새 파일은 기본적으로 Git에서 무시한다. 허용된 예제 파일을 실제 데이터로 교체하거나 강제 추가하면 이 보호가 적용되지 않는다. 배포 전 변경 내역과 작성자 정보까지 검토한다.
