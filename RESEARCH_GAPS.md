# 고장 디스크 복구에서 어느 시점에 읽기를 멈출 것인가

**제안**  복구를 중단했던 사람이 이미 가진 이미지·진행표·파일 사본을 모아, 지금 꺼낼 수 있는 파일과 추가 읽기로 얻을 수 있는 최대 이득을 보여 주는 기능부터 검증한다. 파일의 버전이나 원본 일치 근거가 부족할 때 판단을 유보하는 능력도 측정한다.

## 조사 범위

HDD·USB에서 읽기 오류가 발생한 뒤 일부 자료만 남은 상황을 중심으로 조사했다. 저장장치 신뢰성, 디지털 포렌식, 포맷별 파일 재조립, 백업과 보존 사용자 연구를 함께 검색했다. 아래 19건은 원문의 결론 또는 결론·향후 연구 장을 열어 확인한 자료다. 같은 논문의 사본과 발표본은 한 번만 셌다. 학위논문, 기술보고서, 실무 사례와 동료 심사 논문이 섞여 있어 근거의 무게가 다르다.

[검색 기록](RESEARCH_SEARCH.md)은 검색어와 범위를 재현하기 위한 자료다. 웹 검색 45회에서 수집한 결과 항목 220개는 학술 논문 수가 아니다. 추가로 arXiv 전문 검색과 참고문헌 추적을 사용했다. 초록만 보이는 자료, 검색어와 무관한 결과, 제품 소개는 결론 표에서 제외했다. 전문 데이터베이스 전체를 망라하거나 독립된 두 명이 선별한 체계적 문헌고찰은 아니다. 국내 논문과 비공개 상용 알고리즘의 누락 가능성이 크다.

## 1. 실제로 누가 어려움을 겪는가

- **개인 사용자**  독일·영국·미국 1,423명 중 656명(46%)이 손실을 경험했다. 연구진은 복구를 시도한 사람 중 70%가 일부만 되찾았다고 보고했다. 이 수치는 다양한 손실 원인을 합산한 설문 결과다. 배드섹터의 유병률이나 특정 제품 구매 의향으로 환산할 수 없다. [Wunder 외, CHI 2025, 1·7절](https://strathprints.strath.ac.uk/92011/1/Wunder-etal-ACM-CHI-2025-Achieving-resilience-data-loss-and-recovery.pdf)
- **오래 걸리는 마지막 단계**  부분 이미지에서 어떤 파일을 꺼낼 수 있는지, 수개월간 99%에서 남은 특정 구간에 집중할 수 있는지 묻는 공개 사례가 있다. 선택 편향이 큰 사례 두 건이다. [부분 이미지 질문](https://www.reddit.com/r/datarecovery/comments/1h85c98) · [장기 재시도 질문](https://www.reddit.com/r/datarecovery/comments/1bc5wp0)
- **여러 사본 소유자**  같은 파일의 두 사본이 다를 때 어느 쪽이 손상됐는지 알기 어렵다는 질문도 있다. 한 사본을 복제한 여러 파일은 독립된 증거가 아니다. [사본 충돌 사례](https://www.reddit.com/r/DataHoarder/comments/19795b5)
- **디지털 보존 담당자**  미술관 공동 연구에서는 허용할 불량 섹터 수를 일률적으로 정하지 못해 자료의 성격과 대체 사본 가능성을 고려했다. 개인 복구와 보존기관의 요구가 동일하다고 가정하지 않는다. [Colloton 외, Bad sectors와 Conclusion](https://resources.culturalheritage.org/emg-review/volume-6-2019-2020/colloton/)

## 2. 원문 결론에서 확인한 것

각 행의 가운데는 연구 결과를 요약했다. 오른쪽은 이 프로젝트에 적용할 때의 해석이다.

| 원문과 확인 위치 | 저자의 결론·한계 | 이 프로젝트에 주는 제약 |
|---|---|---|
| [Issues with Imaging Drives Containing Faulty Sectors, 4–5절](https://dfrws.org/sites/default/files/session-files/2007_USA_paper-issues_with_imaging_drives_containing_faulty_sectors.pdf) | 특정 과거 Linux ATA 환경에서 dd 계열이 오류에 인접한 정상 섹터를 최대 7개 놓쳤다. USB·SATA와 시간 영향은 후속 과제로 남겼다. | GNU ddrescue의 현행 동작에 그대로 적용할 수 없다. 고장 위치 외에 함께 잃은 정상 바이트를 센다. |
| [An Analysis of Latent Sector Errors, 8절](https://people.eecs.berkeley.edu/~randy/Courses/CS294.F07/11.1.pdf) | 후속 오류가 시간상 모였고 소수의 오류도 손실로 이어졌다. | 독립 무작위 오류만으로 시험하면 부족하다. 운영 중인 데이터센터의 스크러빙 권고를 고장 원본에 적용하지 않는다. |
| [An Analysis of Data Corruption in the Storage Stack, 8절](https://www.usenix.org/legacy/events/fast08/tech/full_papers/bairavasundaram/bairavasundaram.pdf) | 153만 디스크에서 체크섬 불일치와 식별 및 패리티 불일치를 구분했다. 오류가 시간·공간상 독립적이지 않았다. | 읽기 성공 표시만으로 내용 일치를 주장할 수 없다. |
| [Failure Trends in a Large Disk Drive Population, 결론](https://static.usenix.org/events/fast07/tech/full_papers/pinheiro/pinheiro.pdf) | 일부 SMART 신호와 고장이 연관됐으나 신호 없이 고장 난 디스크도 많았다. | SMART 무경고를 읽기 허가나 잔여 수명으로 바꾸지 않는다. |
| [LOGI, 8절](https://myslu.stlawu.edu/~kangstadt/papers/promise22-logi.pdf) | 열 손상 관측을 모사한 모델에서 카버와 파일시스템별 결과가 달랐다. | 장애의 배치와 종류를 따로 보고한다. 열 손상 모델의 결과를 USB 접촉 오류에 옮기지 않는다. |
| [Errors in Flash-Memory-Based SSDs, 8절](https://ssd.borecraft.com/documents/Errors_in_Flash_SSDs.pdf) | NAND 물리 오류와 완화·복구 기법이 소자와 제어 방식의 영향을 받는다. | OS가 읽는 논리 블록과 칩 내부의 오류 정정은 다른 층이다. |
| [Improving the Reliability of Chip-Off Forensic Analysis, 8절](https://research.ece.cmu.edu/safari/pubs/flash-memory-chip-off-forensics-reliability_dfrws17.pdf) | 실험한 플래시에서 보관 지연과 가열이 오류를 늘렸고 칩 수준의 읽기 재시도가 일부를 완화했다. | USB에서 같은 논리 읽기를 반복하면 같은 효과가 난다는 근거가 없다. |
| [Rapid Forensic Imaging with Sifting Collectors, 결론](https://www.grierforensics.com/wp-content/uploads/Rapid-forensic-imaging-of-large-disks-with-sifting-collectors.pdf) | 수집할 데이터와 수집 방식을 분리하면서 기존 분석 도구와 호환할 수 있었다. | 선별 복제 자체는 선행 기술이다. |
| [Selective Imaging of File System Data on Live Systems, 6절](https://arxiv.org/pdf/2012.02573) | 동작 중인 원본은 수집 중 변화할 수 있고 사후 검토가 기록에 의존한다. | 출처와 시점을 보존한다. 오프라인 원본과 라이브 시스템의 위험은 다르다. |
| [High-Value Evidence Area, 8절](https://www.mdpi.com/2079-9292/15/14/3024) | Windows 증거를 계층화하고 여러 종류의 기록을 연결했다. | 의존성 기반 우선순위는 이미 연구됐다. 개인이 보존하려는 가치와 수사상 가치는 구별한다. |
| [HVEA-SIFTING, 6절](https://www.mdpi.com/2673-6756/6/4/102) | 완성된 Windows 이미지 9개에서 의존성에 따라 선별하고 제외 항목을 기록했다. 실제 수집 시점에 적용하는 일을 후속 연구로 제시했다. | 가장 가까운 선행 연구다. 이미 완성된 이미지의 용량 절감률을 고장 원본 읽기 절감률로 바꿀 수 없다. |
| [Standardization of File Recovery Classification and Authentication, 11절](https://tsapps.nist.gov/publication/get_pdf.cfm?pub_id=927146) | 복구 상태의 표준화와 인증 근거가 오해를 줄인다. 추가 증거에 따른 재분류 기록을 제안했다. | 진행표, 형식 검사, 신뢰 해시, 사용자 확인을 각각 저장하고 판단 변경 원인을 남긴다. |
| [Carving Contiguous and Fragmented Files, 6절](https://www.sciencedirect.com/science/article/pii/S1742287607000369?viewFullText=true) | 내부 구조 검사와 조각난 파일 지원이 중요하다고 결론내렸다. | 파일 형식 검사는 후보 축소에 유용하지만 원본과의 동일성을 입증하지 않는다. |
| [Scalpel3, 8–10절, 공개 원고](https://arxiv.org/pdf/2608.20363) | 쉬운 파일부터 복구하고 블록 지도와 중간 저장을 갱신한다. 구조적 단서가 적은 JPEG에서 재조립 오류가 컸다. | 쉬운 작업 우선과 체크포인트만으로 차별성을 주장하기 어렵다. 결과를 형식별로 나눈다. |
| [Improving Foundations of File Recovery, 박사학위논문 7.1절](https://cs.ou.nl/phd-theses/vincent-van-der-meer-phd-thesis.pdf) | 상세한 조각 배치 정보만으로도 일부 파일을 추측할 수 있어 데이터 공개를 보류했다. | 이름을 지운 LBA 배열도 그대로 공개하지 않는다. 공개 예제는 합성한다. |
| [Reconstructing Files with Out-of-Order Fragments, 학사학위논문 8절](https://cs.ou.nl/members/hugo/supervision/2025-ooocarver-bsc-thesis.pdf) | 순서가 뒤섞인 조각을 다뤘고 다음 위치의 직접 예측보다 후보 순위화를 후속 과제로 제안했다. | 제한된 평가다. 읽기 정책의 효과나 AI가 원본을 생성해도 된다는 근거는 없다. |
| [The Long Term Fate of Our Digital Belongings, 결론](https://www.microsoft.com/en-us/research/wp-content/uploads/2006/05/Archiving2006-marshall.pdf) | 개인 자료가 분산돼 있고 대체 가능한 자료와 유일한 자료가 섞여 있었다. | 확장자만 보고 중요 순위를 정하는 방식에 한계가 있다. |
| [Achieving Resilience, 7절](https://strathprints.strath.ac.uk/92011/1/Wunder-etal-ACM-CHI-2025-Achieving-resilience-data-loss-and-recovery.pdf) | 백업 범위의 이해와 복구 절차의 사용성 개선을 강조했다. | 시험에서 사용자가 실제로 찾으려던 자료와 오판을 측정한다. |
| [Towards Best Practices in Disk Imaging, 결론](https://resources.culturalheritage.org/emg-review/volume-6-2019-2020/colloton/) | 미술관 공동 작업이 이미지 선택·검증·문제 해결 절차를 정립하는 데 기여했다. | 다음 담당자가 근거와 미해결 범위를 재구성할 수 있어야 한다. |

## 3. 이미 해결된 부분

| 주장 | 반례 |
|---|---|
| 여러 손상 사본을 합치면 새롭다 | 동일 내용의 사본에서 읽을 수 있는 범위를 합치는 동작은 이미 있다. 서로 다른 시점의 정상 파일 충돌은 별도 문제다. [GNU ddrescue 1.30 설명서](https://sources.debian.org/src/gddrescue/1.30-1/doc/ddrescue.texi) |
| 오류 위치에서 영향 파일을 찾는 도구가 없다 | 공개 구현이 있다. [ddrescue-bad-files](https://github.com/matheusmoreira/ddrescue-bad-files) · [ddrutility](https://sourceforge.net/projects/ddrutility/) |
| 먼저 필요한 파일만 읽는 것이 핵심 발명이다 | 디렉터리 정보 우선 접근과 필요할 때 읽는 기능을 이미 제공한다. [DeepSpar](https://www.deepspar.com/blog/techniques-of-selective-imaging) · [UFS Explorer](https://www.ufsexplorer.com/feature-catalog/on-demand-drive-imaging/) |
| 재개와 외부 진행표 연결이 독창적이다 | DMDE는 로그 재개와 ddrescue 형식 내보내기를 문서화했다. 로그 재개는 Professional 기능이다. [DMDE](https://dmde.com/manual/copysectors.html) |

이 저장소도 이미 history.py에서 사본과 신뢰 해시, 미확보 구간을 대조한다. 같은 크기나 동일한 내용만으로 사본의 독립성·시점·원본 일치를 알 수 없다. 과거 시험은 [검증 기록](VALIDATION.md)에서 확인할 수 있다.

## 4. 우선순위가 높은 연구 질문

아래 세 가지는 조사 범위에서 직접적인 검증이 충분하지 않았던 가설이다. 세계 최초이거나 시장 수요가 확인됐다는 의미는 없다.

### P0. 추가로 읽을 가치가 있는 파일과 중단 시점

**질문**  이미지, 진행표, 기존 사본과 사용자가 고른 중요한 파일이 있을 때, 원본을 더 읽지 않고 확보 가능한 자료를 먼저 제시하면 같은 읽기 한도에서 유일한 중요 파일을 더 많이 구할 수 있는가?

먼저 파일을 지금 추출 가능, 신뢰할 수 있는 사본 있음, 추가 데이터 필요, 사본 충돌, 위치 불명으로 나눈다. 동일 파일의 여러 사본을 여러 건으로 점수화하지 않는다. 현재 확보한 것과 앞으로 성공하면 확보할 수 있는 최대치를 구분한다. 원본을 다시 읽는 결정은 사용자에게 남긴다.

**계산 예시**  사진 A와 B에 각각 1섹터가 없고 영상 C에 2섹터가 없다. A에는 신뢰 해시가 일치하는 사본이 있다. 중요도는 A 1점, B 1점, C 5점이며 2섹터만 더 읽을 수 있다. 전부 읽힌다는 가정에서 A·B를 고르면 새로 얻는 가치는 1점, C를 고르면 5점이다. C의 한 섹터가 영구 손상이면 C의 완전 복구 이득은 0점이다. 이 반례 때문에 우선순위와 성공 가능성을 합친 숫자 하나를 확정값으로 보여 주면 위험하다. 부분 영상의 가치는 별도 평가한다.

**중단 기준**  위험 신호가 있으면 계획 자체를 보류한다. 위치가 알려지고 사용자가 허용한 범위에서 남은 예산으로 완성 가능한 중요 파일이 없으면 그 사실과 전제를 설명한다. 미확인 메타데이터나 유용한 부분 파일이 있으면 전체 복구 불가라고 결론내리지 않는다. 장치 잔여 수명이나 물리적 안전 확률은 예측하지 않는다.

### P1. 원본 해시가 없을 때 사본의 혈통과 충돌을 설명할 수 있는가

A를 두 번 복사한 B·C와 독립 백업 D가 다르다면 3대 1 다수결은 틀릴 수 있다. 양쪽 모두 정상적으로 열리는 서로 다른 버전일 수도 있다. 확인 가능한 출처와 복사 관계를 기록하고, 출처가 없으면 독립성 미상으로 둔다. 신뢰 해시·바이트 일치·내부 체크섬·디코딩·사용자 확인을 구별한다. 후보를 보존하고 자동 덮어쓰기와 임의 조각 혼합을 금지한다.

시험에는 동일하게 손상된 복제본, 정상 편집본, 0 채움, 유효한 희소 구간, 해시가 있는 양성 대조군을 포함한다. 오답 확정률과 유보율을 함께 공개한다. 무조건 보류하면 정확해 보이는 문제를 막기 위해 정답을 맞힌 파일 수와 사람이 검토한 시간도 센다.

### P2. 검사되지 않은 범위까지 알리는 복구 결과서가 오판을 줄이는가

파싱되지 않은 디렉터리, 위치가 없는 이름, 누락된 메타데이터, 일부만 확보한 파일, 의도한 제외와 읽기 실패를 따로 집계한다. 과거 기록에만 존재하는 이름도 별도 분모로 보인다. 전체 개수가 불명확하면 보이는 파일 중의 비율만 표시한다. 검증된 결과가 늘었는지와 사용자가 “이제 원본을 버려도 된다”고 잘못 판단한 횟수를 함께 측정한다.

## 5. 제품 수요와 알고리즘 효과를 따로 검증하는 방법

1. **먼저 수요를 확인한다.** 복구를 중단한 개인 6명, 여러 사본을 관리하는 개인 3명, 복구·보존 실무자 3명을 초기 인터뷰 대상으로 제안한다. 모집하거나 접촉한 상태는 아니다. 가장 최근 중단한 이유, 중복 작업 시간, 남은 파일 확인 방법, 의사결정을 바꿀 정보부터 묻는다. 기능 설명은 뒤로 미룬다. 담당자에게 원본·로그·화면을 보내도록 요구하지 않는다.
2. **설치 비교 없이 같은 엔진 안에서 분리한다.** 현재 선택 정책을 기준으로 사본 대조만 추가, 중요도와 예산만 추가, 두 기능을 합친 정책을 같은 입력과 장애 일정에 실행한다. 정답은 채점기만 가진다. 예산은 요청 횟수·요청 바이트·전체 시간 각각을 고정한 실험으로 나눈다. 실행 순서를 교차하고 준비·해시·저장 시간까지 기록한다.
3. **실패 패턴을 바꾼다.** NTFS·FAT32·exFAT, 고립·군집·지연·영구 오류·도중 단절·읽기 성공 후 잘못된 내용, 메타데이터 소실, 다른 시점의 사본을 조합한다. 장치별 장애 분포를 모르는 상태에서는 균등 합성 시험과 실제 발생률을 구분한다. 고장 없는 경우와 중단이 유리한 경우를 반드시 넣는다.
4. **주 평가량을 고정한다.** 실험 전 지정한 파일별 중요도를 사용해, 기존에 없었으며 최종 내용이 원본과 일치하는 파일의 중요도 합을 계산한다. 아울러 동일 파일 중복 제외 건수, 전체 일치 바이트, 부분 유용성, 중복 읽기, 미승인 범위 요청, 잘못된 완료 선언, 총 시간을 함께 공개한다. 같은 시나리오 안에서 정책별 차이를 비교하고 디스크 시나리오 단위로 불확실성을 보고한다.
5. **반증 조건을 둔다.** 미승인 읽기 또는 손상본을 원본 일치로 표시하는 회귀가 나오면 출시를 중단한다. 숨겨 둔 시나리오에서 기존 방식보다 중요한 파일을 더 확보하지도 못하고 같은 결과에 필요한 읽기·시간도 줄지 않으면 정책을 기본값으로 채택하지 않는다. 인터뷰에서 반복되는 문제가 보이지 않으면 범용 제품 확대를 보류한다.
6. **AI의 효과는 별도 시험한다.** 같은 판정표와 엔진에 설명만 달리해 사용자가 올바르게 중단·추출·보류하는지 측정한다. AI의 설명이 추가 원본 읽기를 승인하거나 증거 등급을 올릴 수 없도록 한다.

## 6. 이번 개발이 해결한 범위

저장 SMART 보고서의 제한적 요약과 외부 진행표의 좌표 변환은 연구 입력을 준비하는 기능이다. 이미 저장된 자료에 한정되며 사용자가 원본과의 대응 관계를 확인해야 한다. GUI의 **저장 자료 검토**에서 사용할 수 있다. 위 P0–P2 정책과 사용자 연구는 아직 수행하지 않았다. [사용 절차](.agents/skills/media-recovery/references/analysis.md#offline-review)
