"""Numbered, offline-only console. There is no device or copy action in this menu."""
import argparse
from pathlib import Path

from copy_checks import STRONG
from device import Stop
from history import analyze
from triage import read_json

MENU = """
저장매체 복구  |  오프라인 사본 전용
  1  기존 이미지와 복구 폴더 분석
  2  손상 단서와 미확인 파일 검토
  3  읽기 제안량과 보류량 확인
  4  다른 결과 폴더 열기
  0  종료"""

LABELS = {
    "covered_mismatch":"확보된 내용과 다름", "size_mismatch":"크기 다름",
    "zip_crc_mismatch":"ZIP 검사값 불일치", "zip_stream_error":"ZIP 압축 오류",
    "png_crc_mismatch":"PNG 검사값 불일치", "fill_suspect":"균일한 채움, 정상일 수도 있음",
    "zip_crc_ok":"ZIP 내부 검사 통과", "png_crc_ok":"PNG 내부 검사 통과",
    "inconclusive":"내부 검사 불확실", "unchecked":"내부 검사 미지원",
    "matches_image":"이미지와 일치", "hash_conflict":"원본 해시와 충돌",
    "image_conflict":"이미지와 사본에서 같은 내부 오류", "export_conflict":"추출본 내부 오류",
    "held":"읽기 보류", "ambiguous":"경로 중복",
    "not_found":"찾지 못함", "unreadable_stream":"내용 해석 불가",
    "unverified_copy":"사본 미확인", "pending":"추가 읽기 제안", "refine":"정밀 읽기 제안",
}


def ask_path(prompt, optional=False):
    text = input(prompt+" > ").strip().strip('"')
    if not text:
        if optional:
            return None
        raise ValueError()
    return Path(text)


def start():
    print("건강한 저장소에 있는 오프라인 사본만 지정하세요. 결과에는 원래 파일명이 남습니다.")
    image = ask_path("원시 이미지 파일")
    table = ask_path("진행표 파일")
    selection = ask_path("경로 목록 JSON (직접 입력은 Enter)",True)
    if selection is None:
        names = []
        print("이미지 안의 상대 경로를 한 줄에 하나씩 입력하세요. 예시  photos/scan.png")
        while name := input("경로 (입력 완료는 Enter) > ").strip():
            names.append(name.replace("\\","/"))
        if not names:
            raise ValueError()
    else:
        names = read_json(selection)
    copies = ask_path("원래 폴더 구조의 복구본 (없으면 Enter)",True)
    prior = ask_path("번호별 P2 결과 폴더 (없으면 Enter)",True)
    exclude = ask_path("제외 목록 JSON (없으면 Enter)",True)
    unit = int(input("논리 섹터 크기 512 또는 4096 (기본 512) > ").strip() or "512")
    out = ask_path("새 결과 폴더")
    analyze(image,table,out,names,copies=copies,prior=prior,exclude=exclude,unit=unit)
    return out


def review(report):
    show = input("개인 파일명을 이 화면에 표시할까요? (y/N) > ").lower()=="y"
    count = 0
    for i,row in enumerate(report["files"],1):
        checks = set(row.get("copy_checks",[]))
        status = row["status"]
        if not checks.intersection(STRONG|{"fill_suspect"}) and status not in LABELS:
            continue
        name = "".join(c if c.isprintable() else "?" for c in row["name"]) if show else ""
        labels = [LABELS.get(c,"기타") for c in sorted(checks)]
        print(f"{i:05d}",LABELS.get(status,"사본 확인")," / ".join(labels),name)
        count += 1
        if count%20 == 0 and input("계속 Enter, 중단 q > ").lower()=="q":
            return
    print("검토 항목",count,"개. 내부 검사 통과만으로 원본과 같다고 확정할 수 없습니다.")


def plan(report):
    s = report["summary"]
    print("선택",len(report["files"]),"개 | 경고",len(s["warnings"]),"건")
    checks = s.get("copy_checks",{})
    print("내용·크기·검사값 충돌",sum(int(checks.get(c,0)) for c in STRONG),"건 | 채움 의심",
          int(checks.get("fill_suspect",0)),"건")
    print("미확인 사본이 남은 파일",int(s["statuses"].get("unverified_copy",0)),"개")
    for key,label in [("sweep_bytes","첫 읽기"),("refine_bytes","정밀 읽기"),("held_bytes","보류")]:
        print(label,format(int(s[key]),","),"바이트")
    print("채움 의심 구간 추가 고려", "켜짐" if report.get("retry_fill") else "꺼짐")
    print("장치 읽기를 실행하지 않습니다. 경고와 세부 내용은 비공개 report.json을 검토하세요.")


def menu(folder=None):
    while True:
        print(MENU)
        try:
            choice = input("번호 > ").strip()
            if choice=="0":
                return
            if choice=="1":
                folder = start()
                print("분석 완료")
                choice = "3"
            if choice=="4" or (folder is None and choice in ("2","3")):
                folder = ask_path("report.json이 있는 결과 폴더")
                if choice=="4":
                    choice = "3"
            if choice in ("2","3"):
                report = read_json(folder/"report.json")
                (review if choice=="2" else plan)(report)
        except (Stop, OSError, ValueError, TypeError, KeyError, IndexError, AttributeError,
                OverflowError, RecursionError):
            print("입력과 폴더를 확인하세요. 진행 중이던 분석 결과는 사용하지 마세요.")
            folder = None
        except (EOFError,KeyboardInterrupt):
            return


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder",nargs="?",type=Path)
    menu(parser.parse_args().folder)
