# 고장 HDD와 USB의 복구 판단

데이터가 하나뿐이라면 고장 장치의 재사용보다 현재 읽을 수 있는 데이터를 보존하는 일이 우선이다. 아래 징후는 원인을 좁히는 단서다. 같은 증상에 전원, 연결 장치, 펌웨어, 헤드, 플래터 등 여러 원인이 있을 수 있다. 모델명이나 오류 문구만으로 부품 고장을 확정하지 않는다. [Seagate HDD 문제 해결](https://www.seagate.com/gb/en/support/kb/internal-hard-drive-troubleshooter-006183en/) · [ACE Lab의 WD 장애 사례](https://blog.acelab.eu.com/pc-3000-hdd-how-to-find-out-the-problems-in-wd-marvell-drives)

| 증상 | 사용자 판단 | 전문 복구에서 하는 일 |
|---|---|---|
| 정상 모델·용량으로 안정적으로 인식되고 일부 읽기만 실패 | 중요한 파일의 우선순위를 정한다. 하드웨어 위험 징후가 없다면 읽기 전용 원본에서 정상 구간부터 별도 저장매체에 이미지로 보존한다. 실패 구간과 진행 기록을 보관하고 이후 분석은 사본에서 한다. | 장치가 계속 응답하는 범위에서 선택 복제와 제한 재시도를 한다. 확보 못 한 바이트는 미확보로 표시한다. [GNU ddrescue 매뉴얼](https://manpages.debian.org/trixie/gddrescue/ddrescue.1.en.html) |
| HDD가 긁히거나 갈리는 소리, 평소 없던 반복적인 큰 클릭, 낙하·침수 뒤 작동 이상 | 작업을 중단한다. 갈리는 소리가 나면 즉시 전원을 끈다. 손상 의심 장치를 반복해서 켜거나 밀폐 하우징을 열지 않는다. | 헤드와 플래터를 검사하고 필요한 경우 클린룸에서 맞는 기증 부품을 사용한다. 안정적으로 읽히는 표면·구간을 먼저 보존할 수 있다. 긁히거나 손실된 표면의 데이터를 모두 되살릴 수 있다는 보장은 없다. [Seagate HDD 문제 해결](https://www.seagate.com/gb/en/support/kb/internal-hard-drive-troubleshooter-006183en/) · [Ontrack의 물리 복구 절차](https://www.ontrack.com/en-us/articles/recovery-process) |
| HDD의 식별 정보가 틀리거나 용량이 0으로 표시됨, 준비 상태가 되지 않음 | 일반 소프트웨어 복제를 멈추고 진단을 의뢰한다. 무작정 펌웨어를 갱신하거나 인터넷에서 찾은 서비스 명령을 실행하지 않는다. | PC-3000 Express와 Data Extractor 같은 전용 도구로 모델별 ROM과 서비스 영역, 헤드 응답 상태를 조사한다. 정상 주소 공간을 읽을 수 있도록 필요한 경우에만 조치한 뒤 이미지로 확보한다. [ACE Lab PC-3000 Express](https://www.acelab.eu.com/pc3000.Express.php) · [Seagate 펌웨어 갱신 주의사항](https://www.seagate.com/support/kb/firmware-update-utility-instructions-and-faq-004559en/) |
| HDD가 돌지 않음, 타는 냄새나 전원 사고, 외장 케이스·USB 연결부 손상 | 타는 냄새나 전원 사고가 있으면 재연결하지 않는다. 정상 케이블·전원으로도 문제가 지속되거나 데이터가 하나뿐이면 원래 케이스와 보드를 함께 보존해 진단을 의뢰한다. | 전문가는 전원부, 기판, USB 브리지, 내부 장치를 분리 진단한다. HDD 기판은 모델이 같아도 장치별 ROM 정보가 필요할 수 있다. 하드웨어 암호화 모델은 원래 케이스와 기판, 자신이 보유한 정상 잠금 해제 수단을 함께 보존한다. [ACE Lab의 기판·ROM 진단 사례](https://blog.acelab.eu.com/pc-3000-hdd-how-to-find-out-the-problems-in-wd-marvell-drives) · [WD My Book 사용자 매뉴얼](https://documents.westerndigital.com/content/dam/doc-library/en_gb/assets/public/wd/product/external-storage/my_book/my-book-new/my-book-new-user-manual.pdf#page=6) |
| USB 저장장치가 인식되지만 읽는 중 반복해서 끊기거나 응답이 멈춤 | 연결이 반복해서 끊기거나 용량이 바뀌면 재개를 중단한다. 파손·발열·침수 징후나 대체 불가능한 데이터가 있으면 먼저 전문 진단을 의뢰한다. | 장치가 읽기에 간헐적으로 응답하면 DeepSpar USB Stabilizer 같은 장비로 쓰기를 차단하고 멈춘 요청 및 연결 복구를 제어해 이미징을 시도할 수 있다. [DeepSpar USB Stabilizer](https://www.deepspar.com/usb-stabilizer) |
| USB 플래시가 장치로만 인식되고 미디어 없음이 반복됨, 복구할 주소 공간이 표시되지 않음 | 데이터가 필요하면 초기화, 포맷, 컨트롤러 공장 초기화 도구를 사용하지 않는다. 접수 시 증상과 시도한 작업을 전달한다. | 전문가는 커넥터·전원·컨트롤러를 먼저 확인한다. 표준 인터페이스로 접근할 수 없는 경우 지원되는 모델에서 PC-3000 Flash 등으로 NAND를 직접 읽고 오류 정정 및 논리 블록 매핑을 분석한다. 모놀리식 제품은 별도 접속 장비가 필요할 수 있다. 물리 손상과 모델 지원에 따라 회수 가능 범위가 달라진다. [ACE Lab PC-3000 Flash](https://www.acelab.eu.com/pc3000flash.php) |

## 작업 중단과 인계

- Windows가 초기화나 포맷을 제안하면 취소한다. 원본에서 파일 시스템 수리나 전체 표면 검사를 실행하지 않는다. 원본의 정상 구간을 읽을 수 있는 동안 필요한 이미지와 진행 기록을 별도 매체에 보존한다. [GNU ddrescue 매뉴얼](https://manpages.debian.org/trixie/gddrescue/ddrescue.1.en.html)
- 복제 중 기존과 다른 용량·장치 정보, 새 기계음, 연결 해제, 지속적인 응답 정지가 나타나면 추가 읽기를 멈춘다. 새로 연결한 장치를 같은 원본으로 자동 간주하지 않는다. 일시정지 요청이 드라이버에 이미 들어간 읽기를 즉시 끝낸다고 가정해서는 안 된다.
- 전문 업체에는 매체 유형, 확인한 증상과 발생 경위, 기존 이미지와 진행표가 있는지, 이미 시도한 작업, 우선 복구할 자료를 알려준다. 원본 부품은 버리지 않는다. 개인 파일명, 일련번호, 진행표, 이미지, 결과는 공개 저장소에 올리지 않는다.
- 이 GUI와 GNU ddrescue는 운영체제가 읽기 요청을 전달할 수 있는 원본의 데이터 보존에 사용한다. PCB·헤드·플래터 수리, 펌웨어·서비스 영역 진단, NAND 직접 판독에는 장치별 전문 장비와 작업 환경이 필요하다. 가상 읽기 오류 시험의 복구율은 이러한 물리 고장의 회수 가능성을 예측하지 못한다.
