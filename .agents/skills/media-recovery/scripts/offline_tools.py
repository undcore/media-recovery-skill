"""Review user-selected local recovery artifacts without opening a device."""
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from device import Stop
from explorer import FONT, INK, MUTED, WHITE, frame, label
from fusion import combine
from map_bridge import review_map, write_coverage
from smart_report import SmartReportError, load_smart_report


SMART_STATUS = {
    "critical": "심각한 징후",
    "warning": "주의 징후",
    "no_flags": "인식 가능한 경고 없음",
    "unknown": "판정 자료 부족",
}
SMART_FINDINGS = {
    "smart_status_failed": "SMART 자체 판정 실패",
    "report_incomplete": "보고서 일부 누락",
    "ata_reallocated_sectors": "재할당 섹터",
    "ata_pending_sectors": "재할당 대기 섹터",
    "ata_offline_uncorrectable": "오프라인에서 수정하지 못한 섹터",
    "ata_interface_crc_errors": "인터페이스 CRC 오류",
    "ata_prefail_threshold": "고장 예측 속성 임계값 도달",
    "ata_past_threshold": "이전 임계값 도달 기록",
    "ata_error_log": "ATA 오류 기록",
    "ata_self_test_log": "이전 자체 검사 오류",
    "nvme_critical_warning": "NVMe 심각 경고 코드",
    "nvme_media_errors": "미디어 및 데이터 무결성 오류",
    "nvme_low_available_spare": "예비 용량 부족",
    "nvme_endurance_used": "수명 사용률",
}
MAP_ERRORS = {
    "external_domain_map": "읽기 범위표 대신 실제 ddrescue 복제 진행표를 선택하세요.",
    "unsupported_external_map": "지원하는 형식은 GNU ddrescue 진행표입니다.",
    "invalid_map_geometry": "섹터 크기와 대응하는 두 바이트 위치를 확인하세요.",
    "map_limit": "진행표 크기나 구간 수가 지원 한도를 초과했습니다.",
    "changed_external_map": "진행표가 변경됐습니다. 다시 분석하세요.",
    "changed_source": "이미지가 변경됐습니다. 다시 분석하세요.",
    "invalid_map_destination": "새 로컬 진행표 파일을 지정하세요.",
}
MERGE_STATUS = {
    "merged": "통합 검증 완료",
    "verified_copy": "기존 사본 검증 완료",
    "conflict": "사본 내용 충돌",
    "incomplete": "미확보 구간 있음",
    "unverified": "원본 해시 검증 미완료",
    "hash_mismatch": "원본 해시 불일치",
    "invalid": "사본 자료 오류",
    "missing": "사용 가능한 사본 없음",
}


def smart_summary(report):
    protocols = {"ata": "ATA", "nvme": "NVMe", "unknown": "미확인"}
    lines = [f"프로토콜  {protocols[report['protocol']]}",
             f"판정  {SMART_STATUS[report['status']]}", ""]
    for finding in report["findings"]:
        name = SMART_FINDINGS.get(finding["code"], "추가 징후")
        lines.append(f"{name}  {finding['value']:,}")
    lines.extend(("", "저장 당시의 SMART 기록입니다. 현재 상태나 복제 안전을 보장하지 않습니다."))
    return "\n".join(lines)


def map_summary(review):
    rows = (("이미지 전체", review.image_size), ("확보 표시", review.covered_bytes),
            ("미확보 합계", review.uncovered_bytes), ("  미확인", review.unknown_bytes),
            ("  읽기 실패", review.bad_bytes), ("  보류", review.deferred_bytes),
            ("이미지 범위 밖 기록", review.outside_bytes))
    return "\n".join([f"{name}  {amount:,} B" for name, amount in rows] +
                     ["", "확보 표시는 이미지 내용이 원본과 일치하는지 검증하지 않습니다."])


class OfflineTools:
    def __init__(self, app):
        self.app = app
        self.start_controls = len(app.controls)
        self.review = None
        self.smart_report = None
        self.paths = {}
        self.merge_folders = []
        self.merge_hashes = None
        self.merge_review = None
        self.win = tk.Toplevel(app.root)
        self.win.title("저장 자료 검토")
        self.win.geometry("620x500")
        self.win.minsize(540, 440)
        self.win.transient(app.root)
        self.win.protocol("WM_DELETE_WINDOW", self.close)
        self.win.bind("<Escape>", lambda _: self.close())

        self.tabs = tabs = ttk.Notebook(self.win)
        tabs.pack(fill="both", expand=True, padx=12, pady=(12, 6))
        smart = frame(tabs, padx=12, pady=10)
        maps = frame(tabs, padx=12, pady=10)
        merge = frame(tabs, padx=12, pady=10)
        tabs.add(smart, text="SMART 보고서")
        tabs.add(maps, text="ddrescue 진행표")
        tabs.add(merge, text="사본 통합")
        self.smart_tab(smart)
        self.map_tab(maps)
        self.merge_tab(merge)

        foot = frame(self.win, padx=12, pady=6)
        foot.pack(fill="x")
        self.notice = tk.StringVar(value="안정된 로컬 사본을 선택하세요.")
        label(foot, "", 13, MUTED, textvariable=self.notice,
              wraplength=390, justify="left").pack(side="left", fill="x", expand=True)
        self.app.btn(foot, "닫기", self.close).pack(side="right")
        self.win.grab_set()

    def close(self):
        if not self.app.busy:
            del self.app.controls[self.start_controls:]
            self.win.destroy()

    def result_box(self, parent):
        region = frame(parent)
        region.pack(fill="both", expand=True, pady=(8, 0))
        box = tk.Text(region, width=1, height=4, bg=WHITE, fg=INK, font=(FONT, -13),
                      relief="flat", padx=8, pady=6, wrap="word", state="disabled")
        scroll = ttk.Scrollbar(region, orient="vertical", command=box.yview)
        box.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        box.pack(side="left", fill="both", expand=True)
        return box

    def show(self, box, text):
        box.configure(state="normal")
        box.delete("1.0", "end")
        box.insert("1.0", text)
        box.configure(state="disabled")

    def smart_tab(self, tab):
        row = frame(tab)
        row.pack(fill="x")
        label(row, "이미 저장한 smartctl JSON 파일", 13, MUTED).pack(side="left")
        self.smart_button = self.app.btn(row, "보고서 열기", self.open_smart, True)
        self.smart_button.pack(side="right")
        self.smart_result = self.result_box(tab)

    def open_smart(self):
        path = filedialog.askopenfilename(parent=self.win, title="저장된 SMART JSON 선택",
                                          filetypes=[("SMART JSON", "*.json"), ("모든 파일", "*")])
        if not path:
            return
        self.smart_report = None
        self.show(self.smart_result, "")

        def done(report):
            self.smart_report = report
            self.show(self.smart_result, smart_summary(report))
            self.notice.set("SMART 보고서 검토 완료")

        self.run("저장된 SMART 보고서 검토 중", lambda: load_smart_report(Path(path)), done,
                 "SMART JSON 파일을 읽을 수 없거나 지원하지 않는 형식입니다.")

    def map_tab(self, tab):
        label(tab, "같은 복제 작업의 원시 이미지와 실제 ddrescue 진행표를 선택하세요."
              "\n읽기 범위표는 제외됩니다.",
              13, MUTED, wraplength=470, justify="left").pack(fill="x")
        for key, name in (("image", "원시 이미지"), ("source_map", "ddrescue 진행표")):
            row = frame(tab)
            row.pack(fill="x", pady=(4, 0))
            selected = tk.StringVar(value=f"{name} 미선택")
            label(row, "", 13, MUTED, textvariable=selected).pack(side="left")
            self.app.btn(row, f"{name} 선택", lambda k=key, n=name, s=selected:
                         self.choose_input(k, n, s)).pack(side="right")

        geometry = frame(tab)
        geometry.pack(fill="x", pady=(6, 0))
        self.unit = tk.StringVar(value="512")
        self.source_offset = tk.StringVar(value="0")
        self.image_offset = tk.StringVar(value="0")
        label(geometry, "섹터 (B)").pack(side="left")
        self.app.combo(geometry, self.unit, ["512", "4096"], 6).pack(side="left", padx=(4, 12))
        for name, variable in (("원본 시작 (B)", self.source_offset), ("이미지 시작 (B)", self.image_offset)):
            label(geometry, name).pack(side="left")
            self.app.field(geometry, variable, 11).pack(side="left", padx=(4, 12))
        label(tab, "두 시작 위치는 서로 대응하는 바이트입니다. 일반 전체 복제는 둘 다 0입니다.",
              12, MUTED, wraplength=470, justify="left").pack(fill="x", pady=(5, 0))
        actions = frame(tab)
        actions.pack(fill="x", pady=(6, 0))
        self.save_button = self.app.btn(actions, "새 진행표 저장", self.save_map)
        self.save_button.pack(side="right")
        self.save_button.state(["disabled"])
        self.review_button = self.app.btn(actions, "진행표 분석", self.review_inputs, True)
        self.review_button.pack(side="right", padx=(0, 8))
        self.review_button.state(["disabled"])
        self.map_result = self.result_box(tab)
        for variable in (self.unit, self.source_offset, self.image_offset):
            variable.trace_add("write", self.invalidate_review)

    def choose_input(self, key, name, selected):
        path = filedialog.askopenfilename(parent=self.win, title=f"로컬 {name} 파일 선택")
        if path:
            self.paths[key] = Path(path)
            selected.set(f"{name} 선택됨")
            self.invalidate_review()
            if len(self.paths) == 2:
                self.review_button.state(["!disabled"])

    def invalidate_review(self, *_):
        self.review = None
        self.show(self.map_result, "")
        self.save_button.state(["disabled"])

    def review_inputs(self):
        self.invalidate_review()
        try:
            unit = int(self.unit.get())
            offsets = (int(self.source_offset.get()), int(self.image_offset.get()))
        except ValueError:
            self.notice.set("시작 위치를 10진수 바이트로 입력하세요.")
            return
        image, source_map = self.paths["image"], self.paths["source_map"]

        def done(review):
            self.review = review
            self.show(self.map_result, map_summary(review))
            self.save_button.state(["!disabled"])
            self.notice.set("진행표 분석 완료")

        self.run("저장된 ddrescue 진행표 검토 중",
                 lambda: review_map(image, source_map, unit, *offsets), done,
                 "진행표나 이미지 파일 형식, 대응 위치와 접근 권한을 확인하세요.")

    def save_map(self):
        review = self.review
        if review is None or not messagebox.askyesno(
                "새 진행표 저장", "이미지와 진행표가 같은 복제 작업의 자료이며 두 시작 위치가 맞습니까?"
                "\n새 진행표는 오프라인 프로젝트에 사용할 수 있습니다. 비공개로 보관하세요.", parent=self.win):
            return
        path = filedialog.asksaveasfilename(parent=self.win, title="새 비공개 진행표 파일 지정",
                                            initialfile="ImportedProgress.map", defaultextension=".map",
                                            confirmoverwrite=False)
        if path:
            self.run("새 오프라인 진행표 저장 중", lambda: write_coverage(review, Path(path)),
                     lambda _: self.notice.set("새 진행표 저장 완료"),
                     "새 파일 이름과 로컬 폴더의 쓰기 권한을 확인하세요.")

    def merge_tab(self, tab):
        label(tab, "동일한 원본 파일을 대상으로 추출한 로컬 사본 폴더 2~8개를 선택하세요."
              " 각 폴더에는 P2 추출 index.json이 있어야 합니다.",
              13, MUTED, wraplength=470, justify="left").pack(fill="x")
        folders = frame(tab)
        folders.pack(fill="x", pady=(4, 0))
        self.merge_folder_count = tk.StringVar()
        label(folders, "", 13, MUTED, textvariable=self.merge_folder_count).pack(side="left")
        self.merge_add_button = self.app.btn(folders, "폴더 추가", self.add_merge_folder)
        self.merge_add_button.pack(side="right")
        self.merge_remove_button = self.app.btn(folders, "마지막 폴더 제거", self.remove_merge_folder)
        self.merge_remove_button.pack(side="right", padx=(0, 8))

        hashes = frame(tab)
        hashes.pack(fill="x", pady=(4, 0))
        self.merge_hash_label = tk.StringVar()
        label(hashes, "", 13, MUTED, textvariable=self.merge_hash_label).pack(side="left")
        self.merge_hash_button = self.app.btn(hashes, "해시 JSON 선택", self.choose_merge_hashes)
        self.merge_hash_button.pack(side="right")
        self.merge_clear_hash_button = self.app.btn(hashes, "해시 해제", self.clear_merge_hashes)
        self.merge_clear_hash_button.pack(side="right", padx=(0, 8))
        label(tab, "내보내려면 원본에서 독립적으로 확보한 신뢰할 수 있는 SHA-256 목록이 필요합니다."
              " 결과 폴더를 비공개로 보관하세요.",
              12, MUTED, wraplength=470, justify="left").pack(fill="x", pady=(5, 0))

        actions = frame(tab)
        actions.pack(fill="x", pady=(6, 0))
        self.merge_save_button = self.app.btn(actions, "검증된 파일 내보내기", self.save_merge)
        self.merge_save_button.pack(side="right")
        self.merge_review_button = self.app.btn(actions, "통합 검토", self.review_merge, True)
        self.merge_review_button.pack(side="right", padx=(0, 8))
        self.merge_result = self.result_box(tab)
        self.invalidate_merge()

    def add_merge_folder(self):
        path = filedialog.askdirectory(parent=self.win, title="P2 추출 사본 폴더 선택", mustexist=True)
        if path:
            folder = Path(path)
            if folder in self.merge_folders:
                self.notice.set("이미 선택한 폴더입니다.")
            else:
                self.merge_folders.append(folder)
                self.invalidate_merge()

    def remove_merge_folder(self):
        self.merge_folders.pop()
        self.invalidate_merge()

    def choose_merge_hashes(self):
        path = filedialog.askopenfilename(parent=self.win, title="신뢰할 수 있는 SHA-256 목록 선택",
                                          filetypes=[("SHA-256 JSON", "*.json")])
        if path:
            self.merge_hashes = Path(path)
            self.invalidate_merge()

    def clear_merge_hashes(self):
        self.merge_hashes = None
        self.invalidate_merge()

    def invalidate_merge(self):
        self.merge_review = None
        self.show(self.merge_result, "")
        count = len(self.merge_folders)
        self.merge_folder_count.set(f"사본 폴더 {count}개 선택")
        self.merge_hash_label.set("해시 목록 선택됨" if self.merge_hashes else "해시 목록 미선택")
        self.merge_add_button.state(["!disabled" if count < 8 else "disabled"])
        self.merge_remove_button.state(["!disabled" if count else "disabled"])
        self.merge_clear_hash_button.state(["!disabled" if self.merge_hashes else "disabled"])
        self.merge_review_button.state(["!disabled" if count >= 2 else "disabled"])
        self.merge_save_button.state(["disabled"])

    def merge_inputs(self):
        return tuple(self.merge_folders), self.merge_hashes

    def review_merge(self):
        self.invalidate_merge()
        folders, hashes = self.merge_inputs()

        def done(review):
            if (folders, hashes) != self.merge_inputs():
                return
            summary = review["summary"]
            rows = [f"{title}  {summary.get(status, 0):,}개" for status, title in MERGE_STATUS.items()]
            self.show(self.merge_result, "\n".join(rows))
            self.merge_review = review["token"]
            if hashes and (summary.get("merged", 0) or summary.get("verified_copy", 0)):
                self.merge_save_button.state(["!disabled"])
            self.notice.set("사본 통합 검토 완료")

        self.run("사본 통합 검토 중", lambda: combine(list(folders), hashes=hashes), done,
                 "사본 폴더와 해시 목록의 형식 및 읽기 권한을 확인한 뒤 다시 검토하세요.", errors={})

    def save_merge(self):
        token = self.merge_review
        folders, hashes = self.merge_inputs()
        if token is None or hashes is None:
            return
        if not messagebox.askyesno(
                "검증된 파일 내보내기", "선택한 사본과 신뢰할 수 있는 해시 목록이 동일한 원본 파일에 대응합니까?"
                "\n검증된 파일과 색인을 새 폴더에 저장합니다.", parent=self.win):
            return
        path = filedialog.asksaveasfilename(parent=self.win, title="새 비공개 결과 폴더 지정",
                                            initialfile="MergedCopies", confirmoverwrite=False)
        if not path or token != self.merge_review or (folders, hashes) != self.merge_inputs():
            return
        self.invalidate_merge()
        self.run("검증된 파일 내보내는 중",
                 lambda: combine(list(folders), hashes=hashes, out=Path(path), expected=token),
                 lambda _: self.notice.set("검증된 파일 내보내기 완료"),
                 "사본과 해시 목록을 다시 검토하고 새 결과 폴더의 위치와 쓰기 권한을 확인하세요.", errors={})

    def run(self, note, action, done, default_error, errors=MAP_ERRORS):
        self.notice.set(note)

        def guarded():
            try:
                return True, action()
            except Stop as exc:
                return False, errors.get(str(exc), default_error)
            except (OSError, SmartReportError):
                return False, default_error

        def finished(result):
            ok, value = result
            if ok:
                done(value)
            else:
                self.notice.set(value)

        self.app.run(note, guarded, finished)
