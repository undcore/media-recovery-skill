"""Present offline budget advice from a reviewed selection."""
from queue import Empty, Queue
from threading import Thread
import tkinter as tk
from tkinter import ttk

from budget import advise
from explorer import BG, MUTED, NAV, STATUS, TEAL, WARNINGS, WHITE, button, clean, frame, label, size, worker


PAGE = 250
MAX_KIB = (1 << 54) - 1
ESTIMATE = "입력한 예산은 제안 계산에 사용합니다. 실제 읽기량은 재시도 등에 따라 달라질 수 있습니다."
REASONS = {
    "proposal": "현재 예산에서 고려할 수 있는 선택입니다.",
    "review_only": "추가 읽기 제안 전에 대조 결과를 확인하세요.",
    "no_fit": "입력한 예산에 맞는 파일 조합을 찾지 못했습니다.",
    "no_work": "예산으로 제안할 추가 읽기 작업이 없습니다.",
}


class BudgetWindow:
    def __init__(self, app):
        self.app = app
        self.preview = app.preview
        self.rows = self.preview.report["files"]
        self.weights = {}
        self.result = None
        self.recommended = set()
        self.recommended_rows = []
        self.running = False
        self.poll_id = None
        self.page = 0
        self.queue = Queue()
        self.win = w = tk.Toplevel(app.root)
        w.title("Media Recovery   ·   읽기 예산 제안")
        w.geometry("850x650")
        w.minsize(750, 570)
        w.configure(bg=BG)
        w.transient(app.root)
        w.protocol("WM_DELETE_WINDOW", self.close)
        w.bind("<Escape>", lambda _: self.close())

        self.budget = tk.StringVar(w, value="0")
        self.importance = tk.StringVar(w, value="1")
        self.only_recommended = tk.BooleanVar(w)
        head = frame(w, NAV, padx=20, pady=13)
        head.pack(fill="x")
        label(head, "읽기 예산 제안", 20, WHITE, True).pack(side="left")
        label(head, "오프라인 계산", 13, "#81ebcf", True).pack(side="right")

        body = frame(w, BG, padx=18, pady=12)
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=1)
        body.rowconfigure(3, weight=1)
        label(body, "대조에서 얻은 예상 읽기량으로 선택을 비교합니다. 실제 읽기량과 복구 여부는 달라질 수 있습니다.",
              13, MUTED, wraplength=710, justify="left").grid(row=0, sticky="ew", pady=(0, 8))
        inputs = frame(body, padx=10, pady=5)
        inputs.grid(row=1, sticky="ew")
        label(inputs, "읽기 예산 (KiB)").pack(side="left", padx=(0, 6))
        self.budget_entry = ttk.Entry(inputs, textvariable=self.budget, width=13)
        self.budget_entry.pack(side="left")
        label(inputs, "1 KiB = 1,024 B", 12, MUTED).pack(side="left", padx=8)
        self.calculate_button = button(inputs, "제안 계산", self.calculate, True)
        self.calculate_button.pack(side="right")
        self.budget_entry.bind("<Return>", lambda _: self.calculate())

        weights = frame(body, padx=10, pady=5)
        weights.grid(row=2, sticky="ew", pady=(1, 0))
        label(weights, "선택 행 중요도 (1–100)").pack(side="left", padx=(0, 6))
        self.importance_entry = ttk.Entry(weights, textvariable=self.importance, width=6)
        self.importance_entry.pack(side="left")
        self.weight_button = button(weights, "중요도 적용", self.set_weight)
        self.weight_button.pack(side="left", padx=6)
        self.importance_entry.bind("<Return>", lambda _: self.set_weight())
        label(weights, "Ctrl 또는 Shift로 여러 행 선택", 12, MUTED).pack(side="right")

        listing = frame(body)
        listing.grid(row=3, sticky="nsew", pady=(1, 0))
        self.table = ttk.Treeview(listing, columns=("name", "status", "cost", "weight", "proposal"),
                                  show="headings", selectmode="extended", height=6)
        for key, title, width, align in (("name", "파일", 268, "w"), ("status", "대조 상태", 140, "w"),
                                         ("cost", "추가 읽기", 92, "e"), ("weight", "중요도", 65, "e"),
                                         ("proposal", "제안 포함", 78, "center")):
            self.table.heading(key, text=title)
            self.table.column(key, width=width, anchor=align, stretch=key == "name")
        scroll = ttk.Scrollbar(listing, orient="vertical", command=self.table.yview)
        scroll.pack(side="right", fill="y")
        self.table.configure(yscrollcommand=scroll.set)
        self.table.pack(side="left", fill="both", expand=True)
        self.table.bind("<<TreeviewSelect>>", self.update_weight_button)

        pages = frame(body, padx=10, pady=3)
        pages.grid(row=4, sticky="ew", pady=(1, 0))
        self.filter_button = ttk.Checkbutton(pages, text="제안 파일만", variable=self.only_recommended,
                                             command=self.first_page)
        self.filter_button.pack(side="left")
        self.next_button = button(pages, "다음 ›", lambda: self.turn(1))
        self.next_button.pack(side="right")
        self.counter = label(pages, "", 12, MUTED)
        self.counter.pack(side="right", padx=6)
        self.prev_button = button(pages, "‹ 이전", lambda: self.turn(-1))
        self.prev_button.pack(side="right")

        card = frame(body, padx=10, pady=6)
        card.grid(row=5, sticky="ew", pady=6)
        self.summary = label(card, "중요도 기본값은 1입니다.", 15, TEAL, True)
        self.summary.pack(fill="x")
        self.counts = label(card, "", 12, MUTED, wraplength=684, justify="left")
        self.counts.pack(fill="x")
        self.notice = label(card, ESTIMATE, 12, MUTED, wraplength=684, justify="left")
        self.notice.pack(fill="x", pady=(3, 0))
        actions = frame(body, BG)
        actions.grid(row=6, sticky="ew")
        button(actions, "닫기", self.close).pack(side="left")
        self.apply_button = button(actions, "제안 파일로 선택 바꾸기", self.apply, True)
        self.apply_button.pack(side="right")
        label(actions, "적용 후 탐색기에서 다시 선택 대조하세요.", 12, MUTED).pack(side="right", padx=8)

        self.budget.trace_add("write", self.clear_result)
        self.mask_trace = app.mask.trace_add("write", self.render_names)
        self.draw()
        self.update_buttons()
        w.grab_set()
        self.budget_entry.focus_set()

    def indices(self):
        return self.recommended_rows if self.only_recommended.get() else range(len(self.rows))

    def display_name(self, index):
        return f"파일 {index+1:05}" if self.app.mask.get() else clean(self.rows[index]["name"])

    def render_names(self, *_):
        for iid in self.table.get_children():
            self.table.set(iid, "name", self.display_name(int(iid)))

    def first_page(self):
        self.page = 0
        self.draw()

    def turn(self, delta):
        self.page += delta
        self.draw()

    def draw(self):
        shown = self.indices()
        pages = max(1, (len(shown) + PAGE - 1) // PAGE)
        self.page = min(max(0, self.page), pages - 1)
        children = self.table.get_children()
        if children:
            self.table.delete(*children)
        for i in shown[self.page * PAGE:(self.page + 1) * PAGE]:
            row = self.rows[i]
            name = row["name"]
            amounts = row.get("bytes")
            cost = size(amounts.get("sweep", 0) + amounts.get("refine", 0)) if amounts else "—"
            self.table.insert("", "end", str(i), values=(self.display_name(i), STATUS.get(row["status"], "확인 필요"),
                              cost, self.weights.get(name, 1), "포함" if name in self.recommended else "—"))
        self.counter.configure(text=f"{len(shown):,}개   {self.page+1} / {pages}")
        self.prev_button.state(["!disabled" if self.page else "disabled"])
        self.next_button.state(["!disabled" if self.page + 1 < pages else "disabled"])
        self.update_weight_button()

    def update_weight_button(self, *_):
        self.weight_button.state(["!disabled" if not self.running and self.table.selection() else "disabled"])

    def update_buttons(self):
        state = ["disabled" if self.running else "!disabled"]
        for control in (self.calculate_button, self.budget_entry, self.importance_entry):
            control.state(state)
        self.update_weight_button()
        option = ["!disabled" if self.recommended else "disabled"]
        self.filter_button.state(option)
        self.apply_button.state(option)

    def clear_result(self, *_):
        had_filter = self.only_recommended.get()
        self.result = None
        self.recommended.clear()
        self.recommended_rows = []
        self.only_recommended.set(False)
        self.summary.configure(text="입력한 예산으로 제안을 계산하세요.")
        self.counts.configure(text="")
        self.notice.configure(text=ESTIMATE)
        if had_filter:
            self.first_page()
        for iid in self.table.get_children():
            self.table.set(iid, "proposal", "—")
        self.update_buttons()

    def set_weight(self):
        selected = self.table.selection()
        if self.running or not selected:
            return
        value = self.importance.get().strip()
        if not value.isdecimal() or len(value) > 3 or not 1 <= int(value) <= 100:
            self.notice.configure(text="중요도를 1에서 100 사이의 정수로 입력하세요.")
            return
        weight = int(value)
        for iid in selected:
            self.weights[self.rows[int(iid)]["name"]] = weight
            self.table.set(iid, "weight", str(weight))
        self.clear_result()
        self.notice.configure(text=f"{len(selected):,}개 파일의 중요도를 {weight}로 설정했습니다.")

    def calculate(self):
        if self.running:
            return
        value = self.budget.get().strip()
        if not value.isdecimal() or len(value) > 17 or int(value) > MAX_KIB:
            self.notice.configure(text=f"읽기 예산을 0에서 {MAX_KIB:,} 사이의 정수 KiB로 입력하세요.")
            return
        self.clear_result()
        self.running = True
        self.update_buttons()
        self.summary.configure(text="선택 파일의 예산 제안을 계산하는 중…")
        preview, budget, weights = self.preview, int(value) * 1024, self.weights.copy()
        Thread(target=worker, args=(self.queue, lambda: advise(preview, budget, weights)), daemon=True).start()
        self.poll_id = self.win.after(40, self.poll)

    def poll(self):
        self.poll_id = None
        try:
            ok, result = self.queue.get_nowait()
        except Empty:
            self.poll_id = self.win.after(40, self.poll)
            return
        self.running = False
        if not ok:
            self.summary.configure(text="예산 제안을 계산하지 못했습니다.")
            self.notice.configure(text="예산을 확인하고 다시 선택 대조하세요.")
            self.update_buttons()
            return
        self.result = result
        self.recommended = set(result["names"])
        self.recommended_rows = [i for i, row in enumerate(self.rows) if row["name"] in self.recommended]
        self.summary.configure(text=f"제안 {len(self.recommended):,}개   ·   예상 읽기 {result['cost']:,} B"
                                    f"   ·   중요도 합계 {result['score']:,}점")
        self.counts.configure(text=f"읽기 후보 {result['eligible']:,}개   ·   보류 {result['held']:,}개"
                                   f"   ·   추가 읽기 없이 추출 가능 {result['ready']:,}개"
                                   f"   ·   기존 사본 일치 {result['saved']:,}개   ·   확인 필요 {result['review']:,}개")
        notes = [REASONS[result["reason"]], ESTIMATE]
        if not result["exact"]:
            notes.append("계산 제한으로 얻은 근사 제안입니다.")
        warnings = result["warnings"]
        if warnings:
            sources = tuple(WARNINGS[key] for key in warnings if key in WARNINGS)
            if sources:
                notes.append("대조 경고 · " + " / ".join(sources))
            if len(sources) < len(warnings):
                notes.append(f"추가로 확인할 경고 {len(warnings) - len(sources):,}건")
        self.notice.configure(text="  ".join(notes))
        for iid in self.table.get_children():
            if self.rows[int(iid)]["name"] in self.recommended:
                self.table.set(iid, "proposal", "포함")
        self.update_buttons()

    def apply(self):
        if not self.recommended or self.app.busy or self.app.preview is not self.preview:
            return
        selection = set(self.recommended)
        self.close()
        self.app.change(selection)
        self.app.say(f"제안 파일 {len(selection):,}개를 선택했습니다. 선택 대조를 다시 실행하세요.")

    def close(self):
        self.app.mask.trace_remove("write", self.mask_trace)
        if self.poll_id is not None:
            self.win.after_cancel(self.poll_id)
        self.win.destroy()
