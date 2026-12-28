"""Offline explorer with an explicit Windows VHD recovery dialog. No device discovery, automatic project loading or telemetry."""
from collections import Counter
from pathlib import Path
from queue import Queue, Empty
from threading import Thread
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from device import Stop
from guided import PROFILES, matches
from project import Project, DIRS, READY, SAVED, load, visible
from review import LABELS

NAV, INK, MUTED, TEAL = "#122b3b","#18354a","#496478","#006d62"
BG, WHITE, EDGE = "#eef3f7","#ffffff","#dae4eb"
FONT = "Malgun Gothic"
FIELDS = [("image","원시 이미지"),("table","진행표  ·  MAP / JSON"),
          ("copies","기존 복구 폴더"),("prior","P2 번호별 결과 폴더"),
          ("patch","추가 복제 폴더"),("exclude","제외 목록"),
          ("hashes","원본 SHA-256 목록"),("extraction_log","추출 로그"),
          ("copy_log","복제 로그")]
FILTERS = {"전체 상태":"all","누락 있음":"missing","이미지 확보":"ready","기존 사본 일치":"saved",
           "추가 읽기":"read","확인 필요":"review","보류":"held","선택한 파일":"selected"}
STATUS = {**LABELS, "covered":"확보·원본 미검증", "incomplete":"누락 있음",
          "saved_matches_image":"사본과 일치","saved_verified":"기존 사본 검증",
          "image_verified":"이미지 검증","unrecorded_verified":"기록 밖 검증",
          "map_covered":"확보·원본 미검증","pending":"추가 읽기","refine":"정밀 읽기"}
ERRORS = {"domain_is_not_progress":"ddrescue 읽기 범위표입니다. 실제 진행표를 선택하세요.",
          "base_mismatch":"기준 이미지나 진행표가 변경됐습니다. 기존 프로젝트와 패치 사용을 중단했습니다.",
          "unbound_patch":"기준 정보가 없는 이전 패치입니다. 오프라인 대조만 가능합니다.",
          "check_pair":"같은 원본에서 만든 추가 복제본인지 확인하세요.",
          "changed_project":"입력이 바뀌었습니다. 자료를 다시 불러오세요.",
          "stale_review":"기존 사본이 변경됐습니다. 다시 대조하세요.",
          "inside_input":"입력 폴더 밖에 저장하세요.","existing_output":"새 폴더 이름을 지정하세요.",
          "bad_path":"로컬 절대 경로를 지정하세요.","bad_geometry":"섹터 크기와 시작 위치를 확인하세요.",
          "selection_limit":"선택 목록이 너무 큽니다. 폴더별로 나눠 저장하세요.",
          "review_required":"선택 대조를 먼저 실행하세요.",
          "specify_partition_offset":"볼륨의 시작 위치를 바이트로 입력하세요.",
          "missing_metadata":"목록에 필요한 메타데이터가 누락됐습니다.",
          "invalid_project":"올바른 프로젝트 파일을 선택하세요.",
          "invalid_selection":"대조할 파일을 선택하세요."}
WARNINGS = {"image_newer_than_map":"이미지가 진행표보다 나중에 수정됨",
            "incomplete_inventory":"복구 폴더 일부를 조회하지 못함",
            "extraction_interrupted":"추출 기록이 완료 전에 중단됨",
            "missing_snapshot":"최근 세션 집계 없음", "inventory_differs":"추출 로그와 파일 수 불일치",
            "extraction_regression":"추출 집계가 감소함", "unknown_log_lines":"알 수 없는 추출 로그 형식",
            "copy_interrupted":"복제 기록이 완료 전에 중단됨",
            "copy_snapshot_differs":"복제 로그와 진행표의 확보량 불일치",
            "copy_regression":"복제량 집계가 감소함","metadata_skipped":"일부 메타데이터 누락"}
PAGE = 250


def size(n):
    if n is None:
        return "—"
    for scale,unit in ((1<<40,"TiB"),(1<<30,"GiB"),(1<<20,"MiB"),(1024,"KiB")):
        if n>=scale:
            return f"{n/scale:,.1f} {unit}"
    return f"{n:,} B"


def clean(value):
    return "".join(c if c.isprintable() else "?" for c in value)


def frame(parent, bg=WHITE, **kw):
    return tk.Frame(parent,bg=bg,**kw)


def label(parent, text, px=13, color=INK, bold=False, **kw):
    return tk.Label(parent,text=text,bg=parent["bg"],fg=color,anchor="w",
                    font=(FONT,-px,"bold" if bold else "normal"),**kw)


def button(parent, text, action, primary=False):
    return ttk.Button(parent,text=text,command=action,style="Action.TButton" if primary else "TButton")


def worker(queue, action):
    try:
        queue.put((True,action()))
    except Exception as exc:
        queue.put((False,str(exc) if isinstance(exc,Stop) else ""))


class Explorer:
    def __init__(self, root):
        self.root = root
        root.title("Media Recovery   ·   오프라인 탐색기")
        root.geometry("1160x760")
        root.minsize(960,680)
        root.configure(bg=BG)
        root.protocol("WM_DELETE_WINDOW",self.close)
        self.busy = False
        self.queue = Queue()
        self.current = None
        self.mask = tk.BooleanVar()
        self.complete_only = tk.BooleanVar()
        self.note = tk.StringVar()
        self.style()
        head = frame(root,NAV,height=61)
        head.pack(fill="x")
        head.pack_propagate(False)
        icon = tk.Canvas(head,width=32,height=32,bg=NAV,highlightthickness=0)
        icon.pack(side="left",padx=(23,8))
        for i,h in enumerate((11,20,27,16)):
            icon.create_rectangle(1+i*8,30-h,6+i*8,30,fill="#5ae0be",outline="")
        label(head,"Media Recovery",20,WHITE,True).pack(side="left")
        label(head,"  /  오프라인 탐색기",14,"#acc5d5").pack(side="left")
        label(head,"●  오프라인   ·   이미지 및 가상 디스크",13,"#81ebcf",True).pack(side="right",padx=24)
        foot = frame(root,WHITE,height=38)
        foot.pack(side="bottom",fill="x")
        foot.pack_propagate(False)
        self.bar = ttk.Progressbar(foot,length=115,mode="indeterminate")
        self.notice = label(foot,"",13,MUTED,textvariable=self.note)
        self.notice.pack(side="left",padx=20,fill="x",expand=True)
        self.body = frame(root,BG)
        self.body.pack(fill="both",expand=True,padx=22,pady=14)
        self.form()

    def style(self):
        s = ttk.Style(self.root)
        s.theme_use("clam")
        s.configure(".",font=(FONT,-13),background=WHITE,foreground=INK)
        s.configure("TButton",padding=(11,7),background=WHITE,bordercolor=EDGE,
                    lightcolor=WHITE,darkcolor=WHITE,font=(FONT,-13,"bold"))
        s.map("TButton",background=[("active","#e2eff3")])
        s.configure("Action.TButton",background=TEAL,foreground=WHITE,
                    bordercolor=TEAL,lightcolor=TEAL,darkcolor=TEAL)
        s.map("Action.TButton",background=[("disabled","#94afb4"),("active","#00554c")],
              foreground=[("disabled",WHITE)])
        for kind in ("TEntry","TCombobox"):
            s.configure(kind,padding=5,fieldbackground=WHITE,bordercolor="#c6d5de")
        s.configure("Treeview",rowheight=31,borderwidth=0,background=WHITE,fieldbackground=WHITE)
        s.map("Treeview",background=[("selected","#d8f3ed")],foreground=[("selected",INK)])
        s.configure("Treeview.Heading",font=(FONT,-13,"bold"),background="#e3ecf1",
                    relief="flat",padding=6)
        s.configure("Horizontal.TProgressbar",background=TEAL)

    def close(self):
        if not self.busy:
            self.root.destroy()
        else:
            self.say("작업이 끝나면 창을 닫을 수 있습니다.")

    def say(self, text, error=False):
        self.note.set(text)
        self.notice.configure(fg="#a52d23" if error else MUTED)

    def run(self, text, action, done):
        if self.busy:
            return
        self.busy = True
        self.say(text)
        self.bar.pack(side="right",padx=14)
        self.bar.start(16)
        self.root.configure(cursor="watch")
        self.locked = [c for c in self.controls if "disabled" not in c.state()]
        for c in self.locked:
            c.state(["disabled"])
        Thread(target=worker,args=(self.queue,action),daemon=True).start()

        def poll():
            try:
                ok,data = self.queue.get_nowait()
            except Empty:
                self.root.after(40,poll)
                return
            self.busy = False
            self.root.configure(cursor="")
            self.bar.stop()
            self.bar.pack_forget()
            for c in self.locked:
                c.state(["!disabled"])
            if ok:
                done(data)
            else:
                self.say(ERRORS.get(data,"처리하지 못했습니다. 입력 형식과 파일 위치, 권한을 확인하세요."),True)
        self.root.after(40,poll)

    def reset(self):
        for c in self.body.winfo_children():
            c.destroy()
        self.controls = []

    def btn(self, parent, text, fun, primary=False):
        b = button(parent,text,fun,primary)
        self.controls.append(b)
        return b

    def field(self, parent, variable, width=20):
        entry = ttk.Entry(parent,textvariable=variable,width=width,font=(FONT,-13))
        self.controls.append(entry)
        return entry

    def combo(self, parent, variable, values, width):
        box = ttk.Combobox(parent,textvariable=variable,state="readonly",values=list(values),width=width)
        self.controls.append(box)
        return box

    def form(self, keep=False):
        self.reset()
        self.restore = sorted(self.selected) if keep else []
        if not keep:
            self.baseline = None
            self.complete_only.set(False)
            self.paths = {k:tk.StringVar() for k,_ in FIELDS}
            for key in ("image","table","patch"):
                self.paths[key].trace_add("write",lambda *_:self.paired.set(False))
            self.unit = tk.StringVar(value="512")
            self.offset = tk.StringVar()
        self.paired = tk.BooleanVar()
        top = frame(self.body,BG)
        top.pack(fill="x",pady=(0,10))
        label(top,"복구 프로젝트",23,INK,True).pack(side="left")
        self.btn(top,"HDD · USB 원본 복제",self.direct,True).pack(side="right")
        self.btn(top,"기존 복구 폴더 검사",self.check_folder,True).pack(side="right",padx=8)
        self.btn(top,"프로젝트 열기",self.choose_project).pack(side="right")
        self.offline_button = self.btn(top,"저장 자료 검토",self.open_offline_tools)
        self.offline_button.pack(side="right",padx=(0,8))
        if keep:
            self.btn(top,"새 프로젝트",self.form).pack(side="right",padx=8)
        card = frame(self.body,padx=20,pady=12)
        card.pack(fill="both",expand=True)
        card.columnconfigure(0,weight=1,uniform="pair")
        card.columnconfigure(1,weight=1,uniform="pair")
        label(card,"01    필수 자료",15,TEAL,True).grid(row=0,column=0,sticky="w")
        label(card,"보존한 이미지와 같은 작업의 진행표를 선택하세요.",13,MUTED).grid(row=0,column=1,sticky="e")
        label(card,"02    추가 자료  ·  선택 사항",15,TEAL,True).grid(row=2,column=0,sticky="w",pady=(9,2))
        for i,(k,name) in enumerate(FIELDS):
            group = frame(card)
            group.grid(row=1 if i<2 else 2+i//2,column=i%2,sticky="ew",padx=(0,12) if i%2==0 else (12,0),pady=3)
            label(group,name,13,MUTED).pack(anchor="w")
            self.btn(group,"찾기",lambda key=k:self.browse(key)).pack(side="right",padx=(5,0))
            self.field(group,self.paths[k]).pack(side="left",fill="x",expand=True)
        pair = ttk.Checkbutton(card,text="추가 복제본이 같은 원본에서 생성됐음을 확인했습니다",variable=self.paired)
        pair.grid(row=6,column=1,sticky="sw",padx=10,pady=9)
        self.controls.append(pair)
        opts = frame(card)
        opts.grid(row=7,columnspan=2,sticky="ew",pady=(13,0))
        label(opts,"섹터 크기 (B)").pack(side="left")
        self.combo(opts,self.unit,["512","4096"],7).pack(side="left",padx=(8,24))
        label(opts,"볼륨 시작 (B)  ·  자동 감지는 빈칸").pack(side="left")
        self.field(opts,self.offset,15).pack(side="left",padx=8)
        bottom = frame(self.body,BG)
        bottom.pack(fill="x",pady=(12,0))
        self.open_button = self.btn(bottom,"파일 목록 열기   →",self.open_inputs,True)
        self.open_button.pack(side="right")
        label(bottom,"안정된 로컬 사본만 지정하세요. 프로젝트에 개인 경로와 선택한 파일명이 저장됩니다.",13,MUTED).pack(side="left")
        self.say("파일 탐색과 대조는 입력을 변경하지 않습니다.")

    def browse(self, key):
        dialog = filedialog.askdirectory if key in DIRS else filedialog.askopenfilename
        value = dialog(parent=self.root)
        if value:
            self.paths[key].set(value)
            if key=="patch":
                self.paired.set(False)

    def direct(self):
        from physical import ImagingWindow
        self.imaging = ImagingWindow(self)

    def open_offline_tools(self):
        if not self.busy:
            from offline_tools import OfflineTools
            self.offline = OfflineTools(self)

    def check_folder(self):
        from folder_check import audit
        source = filedialog.askdirectory(parent=self.root,title="안정된 로컬 복구 사본 폴더 선택")
        if not source:
            return
        target = filedialog.asksaveasfilename(parent=self.root,initialfile="CopyReview",
            title="사본 폴더 밖에 새 비공개 결과 폴더 지정",confirmoverwrite=False)
        if not target:
            return
        def done(c):
            self.say("폴더 검사 완료   ·   파일별 내역은 결과 폴더의 private.jsonl에 있습니다.")
            messagebox.showinfo("사본 검사 결과",
                f"형식 검사 통과 {c['passed']:,}개    손상 의심 {c['suspect']:,}개    빈 파일 {c['empty']:,}개\n"
                f"미판정 {c['unknown']:,}개    건너뜀 {c['skipped']:,}건    접근 실패 {c['unavailable']:,}건\n\n"
                "형식 검사만으로 원본 일치를 보장할 수 없습니다. 파일별 내역은 비공개로 보관하세요.",parent=self.root)
        self.run("기존 사본의 파일 형식과 내부 검사값을 확인하는 중",lambda:audit(source,target),done)

    def choose_project(self):
        value = filedialog.askopenfilename(parent=self.root,title="비공개 프로젝트 열기",
                                          filetypes=[("프로젝트","project.json")])
        if value:
            self.read_project(value)

    def read_project(self, path):
        def fill(doc):
            for key,var in self.paths.items():
                var.set(doc["inputs"].get(key,""))
            self.offset.set("" if doc["offset"] is None else str(doc["offset"]))
            self.unit.set(str(doc["unit"]))
            self.paired.set(False)
            self.restore = doc["selection"]
            self.baseline = doc
            self.complete_only.set(doc.get("complete_only") is True)
            self.say(f"선택 {len(self.restore):,}개를 불러왔습니다. 입력 경로를 확인한 뒤 목록을 여세요.")
        self.run("프로젝트 확인 중",lambda:load(path),fill)

    def open_inputs(self):
        paths = {k:v.get().strip().strip('"') for k,v in self.paths.items() if v.get().strip()}
        if not paths.get("image") or not paths.get("table"):
            self.say("이미지와 진행표가 모두 필요합니다.",True)
            return
        offset = self.offset.get().strip()
        if offset and (not offset.isdecimal() or len(offset)>20):
            self.say("볼륨 시작은 0 이상의 바이트 값이어야 합니다.",True)
            return
        unit = int(self.unit.get())
        paired = self.paired.get()
        self.run("이미지에서 폴더와 누락 구간을 읽는 중",
                 lambda:Project(paths,unit,int(offset) if offset else None,paired,self.baseline),self.show)

    def show(self, project):
        self.reset()
        self.current = project
        self.rows = dict(project.rows)
        self.selected = {n for n in self.restore if n in self.rows and self.rows[n]["status"]!="ambiguous"}
        lost = len(self.restore)-len(self.selected)
        self.preview = None
        self.folder = ""
        self.sort = "name"
        self.reverse = False
        self.query = tk.StringVar()
        self.mode = tk.StringVar(value="전체 상태")
        self.page = 0
        self.pending_search = None
        top = frame(self.body,BG)
        top.pack(fill="x",pady=(0,10))
        self.btn(top,"‹  프로젝트 설정",self.back).pack(side="left")
        label(top,project.summary["filesystem"]+"    /    파일 탐색",18,INK,True).pack(side="left",padx=16)
        privacy = ttk.Checkbutton(top,text="이름 숨김",variable=self.mask,command=self.redact)
        privacy.pack(side="right")
        self.controls.append(privacy)
        policy = ttk.Checkbutton(top,text="보류 구간 있는 파일 전체 미루기",
                                 variable=self.complete_only,command=lambda:self.change(self.selected))
        policy.pack(side="right",padx=6)
        self.controls.append(policy)
        self.map_button = self.btn(top,"디스크 지도",self.open_map,True)
        self.map_button.pack(side="right",padx=12)
        self.metrics = []
        stats = frame(self.body,BG)
        stats.pack(fill="x",pady=(0,12))
        for i,title in enumerate(("전체 파일","선택한 파일","선택 중 이미지 누락","추가 읽기 제안","보류 구간")):
            stats.columnconfigure(i,weight=1,uniform="stat")
            card = frame(stats,padx=13,pady=7)
            card.grid(row=0,column=i,sticky="ew",padx=(0,8 if i<4 else 0))
            label(card,title,12,MUTED).pack(anchor="w")
            value = label(card,"—",19,TEAL if i==3 else INK,True)
            value.pack(anchor="w")
            self.metrics.append(value)
        tools = frame(self.body,padx=10,pady=8)
        tools.pack(fill="x")
        label(tools,"검색",13,MUTED,True).pack(side="left",padx=(0,6))
        self.search = self.field(tools,self.query)
        self.search.pack(side="left",fill="x",expand=True)
        self.query.trace_add("write",self.debounce)
        self.combo(tools,self.mode,FILTERS,14).pack(side="left",padx=8)
        self.mode.trace_add("write",lambda *_:self.refresh())
        self.profile = tk.StringVar(value="사진과 문서")
        self.combo(tools,self.profile,PROFILES,11).pack(side="left",padx=(0,4))
        self.btn(tools,"유형 추가",self.add_type).pack(side="left",padx=(0,8))
        self.add_button = self.btn(tools,"검색 결과 선택",self.select_visible)
        self.add_button.pack(side="left")
        self.btn(tools,"선택 해제",lambda:self.change(set())).pack(side="left",padx=(6,0))

        base = frame(self.body,BG)
        base.pack(fill="both",expand=True,pady=1)
        left = frame(base)
        left.pack(side="left",fill="y",padx=(0,1))
        self.folders = ttk.Treeview(left,show="tree",selectmode="browse",height=6)
        self.folders.column("#0",width=202,minwidth=80,stretch=False)
        self.scroll(left,self.folders)
        self.build_folders()
        self.folders.bind("<<TreeviewSelect>>",self.move_folder)
        self.folders.bind("<<TreeviewOpen>>",self.expand)
        right = frame(base)
        right.pack(side="left",fill="both",expand=True)
        self.table = ttk.Treeview(right,columns=("pick","name","status","size","missing","folder"),
                                  show="headings",selectmode="browse",height=6)
        for key,text,w,align in (("pick","선택",52,"center"),("name","파일명",175,"w"),
                                 ("status","상태",133,"w"),("size","크기",87,"e"),
                                 ("missing","누락",87,"e"),("folder","위치",130,"w")):
            self.table.column(key,width=w,minwidth=46,anchor=align,stretch=key in ("name","folder"))
            self.table.heading(key,text=text,command=lambda k=key:self.sort_by(k))
        for tag,color in (("ok",TEAL),("gap","#985414"),("issue","#ad3939"),("plain",INK)):
            self.table.tag_configure(tag,foreground=color)
        self.table.tag_configure("picked",background="#edf9f6")
        self.scroll(right,self.table)
        self.table.bind("<ButtonRelease-1>",self.click)
        self.table.bind("<space>",self.toggle_focus)
        self.table.bind("<Double-1>",self.file_map)
        self.table.bind("<Return>",lambda _:self.open_map())
        self.table.bind("<<TreeviewSelect>>",self.detail)
        pages = frame(self.body,padx=9,pady=4)
        pages.pack(fill="x")
        self.btn(pages,"다음 ›",lambda:self.turn(1)).pack(side="right")
        self.counter = label(pages,"",12,MUTED)
        self.counter.pack(side="right",padx=8)
        self.btn(pages,"‹ 이전",lambda:self.turn(-1)).pack(side="right")
        self.info = label(pages,"",12,MUTED)
        self.info.pack(side="left",fill="x",expand=True)
        self.outcome = label(self.body,"",13,TEAL,True)
        self.outcome.pack(fill="x",pady=(8,0))
        actions = frame(self.body,BG)
        actions.pack(fill="x",pady=(4,0))
        self.save_button = self.btn(actions,"프로젝트 저장",self.choose_save)
        self.save_button.pack(side="right")
        self.inspect_button = self.btn(actions,"선택 대조",self.inspect,True)
        self.inspect_button.pack(side="right",padx=8)
        self.live_button = self.btn(actions,"선택 복구",self.open_live,True)
        self.live_button.pack(side="right",padx=(8,0))
        self.export_button = self.btn(actions,"파일 추출",self.choose_export)
        self.export_button.pack(side="right",padx=(8,0))
        self.details_button = self.btn(actions,"대조 상세",self.details)
        self.details_button.pack(side="right")
        self.budget_button = self.btn(actions,"읽기 예산 제안",self.open_budget)
        self.budget_button.pack(side="right",padx=(0,8))
        self.pieces_button = self.btn(actions,"통합용 추출",self.choose_pieces)
        self.pieces_button.pack(side="left")
        self.refresh()
        self.update_metrics()
        skipped = project.summary["metadata_skipped"]
        self.say(f"목록에서 제외된 메타데이터 {skipped:,}건   ·   복원하지 못한 이전 선택 {lost:,}개"
                 "   ·   진행표상 확보와 원본 일치는 별도입니다.",bool(skipped or lost))

    def open_map(self):
        if self.busy:
            return
        from map_window import MapWindow
        ids = self.table.selection()
        name = self.display.get(ids[0]) if ids else None
        self.map_window = MapWindow(self,name)

    def file_map(self,event):
        iid = self.table.identify_row(event.y)
        if iid and self.table.identify_column(event.x)!="#1":
            self.table.selection_set(iid)
            self.open_map()
            return "break"

    def reveal(self,name):
        self.folder = ""
        self.folders.selection_set("root")
        self.query.set(name if not self.mask.get() else "")
        if self.pending_search is not None:
            self.root.after_cancel(self.pending_search)
            self.pending_search = None
        self.mode.set("전체 상태")
        def highlight():
            if name not in self.matches:
                return
            self.page = self.matches.index(name)//PAGE
            self.draw()
            iid = next(i for i,n in self.display.items() if n==name)
            self.table.selection_set(iid)
            self.table.focus(iid)
            self.table.see(iid)
        self.root.after_idle(highlight)

    def back(self):
        if self.pending_search is not None:
            self.root.after_cancel(self.pending_search)
        self.form(True)

    @staticmethod
    def scroll(parent, tree):
        y = ttk.Scrollbar(parent,orient="vertical",command=tree.yview)
        x = ttk.Scrollbar(parent,orient="horizontal",command=tree.xview)
        tree.configure(yscrollcommand=y.set,xscrollcommand=x.set)
        x.pack(side="bottom",fill="x")
        y.pack(side="right",fill="y")
        tree.pack(fill="both",expand=True)

    def build_folders(self):
        self.children = {}
        for name in self.rows:
            folder = name.rpartition("/")[0]
            while folder:
                parent = folder.rpartition("/")[0]
                siblings = self.children.setdefault(parent,set())
                if folder in siblings:
                    break
                siblings.add(folder)
                folder = parent
        self.nodes = {"root":""}
        self.folders.insert("","end","root",text="전체 폴더",open=True)
        self.populate("root")
        self.folders.selection_set("root")

    def populate(self, node):
        for folder in sorted(self.children.get(self.nodes[node],()),key=str.casefold):
            iid = "dir"+str(len(self.nodes))
            self.nodes[iid] = folder
            self.folders.insert(node,"end",iid,text=self.folder_text(iid))
            if self.children.get(folder):
                self.folders.insert(iid,"end",iid+"-more")

    def folder_text(self, node):
        return "폴더 "+node[3:] if self.mask.get() else clean(self.nodes[node].split("/")[-1])

    def expand(self, event):
        node = self.folders.focus()
        if self.folders.exists(node+"-more"):
            self.folders.delete(node+"-more")
            self.populate(node)

    def move_folder(self, event):
        ids = self.folders.selection()
        if ids and ids[0] in self.nodes:
            self.folder = self.nodes[ids[0]]
            self.refresh()

    def redact(self):
        self.query.set("")
        for node in self.nodes:
            if node!="root":
                self.folders.item(node,text=self.folder_text(node))
        self.refresh()

    def debounce(self,*_):
        if self.pending_search is not None:
            self.root.after_cancel(self.pending_search)
        self.pending_search = self.root.after(160,self.search_now)

    def search_now(self):
        self.pending_search = None
        self.refresh()

    def sort_by(self,key):
        self.reverse = self.sort==key and not self.reverse
        self.sort = key
        self.refresh()

    def refresh(self):
        names = visible(self.rows,self.selected,self.folder,self.query.get(),FILTERS[self.mode.get()])
        def key(n):
            if self.sort=="pick":
                return n not in self.selected
            if self.sort=="name":
                return n.rpartition("/")[2].casefold()
            if self.sort=="folder":
                return n.casefold()
            if self.sort=="status":
                return self.rows[n]["status"]
            return self.rows[n].get("size" if self.sort=="size" else "missing_bytes",-1)
        self.matches = sorted(names,key=key,reverse=self.reverse)
        self.page = 0
        self.draw()

    def turn(self, delta):
        if 0 <= self.page+delta < (len(self.matches)+PAGE-1)//PAGE:
            self.page += delta
            self.draw()

    def draw(self):
        for iid in self.table.get_children():
            self.table.delete(iid)
        start = self.page*PAGE
        self.display = {}
        for i,n in enumerate(self.matches[start:start+PAGE],start):
            row = self.rows[n]
            status = row["status"]
            picked = n in self.selected
            tag = ("issue" if status in ("image_conflict","hash_conflict","ambiguous","unreadable_stream")
                   else "gap" if status in ("incomplete","pending","refine","held","unverified_copy")
                   else "ok" if status in SAVED|{"image_verified","unrecorded_verified"} else "plain")
            folder,_,base = n.rpartition("/")
            if self.mask.get():
                base,folder = f"파일 {i+1:05}","—"
            mark = "—" if status=="ambiguous" else "☑" if picked else "☐"
            values = (mark,clean(base),STATUS.get(status,status),size(row.get("size")),
                      size(row.get("missing_bytes")),clean(folder) or "/")
            iid = self.table.insert("","end",values=values,tags=(tag,"picked" if picked else ""))
            self.display[iid] = n
        self.counter.configure(text=f"{len(self.matches):,}개   {self.page+1} / {max(1,(len(self.matches)+PAGE-1)//PAGE)}")
        self.info.configure(text="선택 칸을 누르거나 스페이스 키로 선택하세요." if self.matches else "일치하는 파일이 없습니다.")

    def detail(self,event):
        ids = self.table.selection()
        if ids and ids[0] in self.display:
            row = self.rows[self.display[ids[0]]]
            notes = [STATUS.get(row["status"],"검토 필요")]
            notes.extend(LABELS.get(c,"기타") for c in row.get("copy_checks",[]))
            if "bytes" in row:
                b = row["bytes"]
                notes.append(f"추가 {b['sweep']+b['refine']:,} B / 보류 {b['hold']:,} B")
            self.info.configure(text="   ·   ".join(notes))

    def click(self,event):
        if self.table.identify_column(event.x)=="#1":
            self.toggle(self.table.identify_row(event.y))

    def toggle_focus(self,event):
        self.toggle(self.table.focus())
        return "break"

    def toggle(self,iid):
        if not self.busy and iid in self.display:
            n = self.display[iid]
            if self.rows[n]["status"]!="ambiguous":
                self.change(self.selected ^ {n},iid)

    def add_type(self):
        self.refresh()
        found = matches(self.matches,self.profile.get())
        self.change(self.selected|{n for n in found if self.rows[n]["status"]!="ambiguous"})
        self.say(f"현재 검색 범위에서 확장자로 {len(found):,}개를 찾았습니다. 선택 대조 후 범위를 확인하세요.")

    def select_visible(self):
        self.refresh()
        self.change(self.selected|{n for n in self.matches if self.rows[n]["status"]!="ambiguous"})

    def change(self, selected, iid=None):
        if self.busy:
            return
        self.selected = selected
        self.preview = None
        if iid and FILTERS[self.mode.get()]!="selected":
            n = self.display[iid]
            self.table.set(iid,"pick","☑" if n in selected else "☐")
            tags = self.table.item(iid,"tags")
            self.table.item(iid,tags=(tags[0],"picked" if n in selected else ""))
        else:
            self.refresh()
        self.update_metrics()
        self.say("선택이 변경됐습니다. 저장 전 선택 대조를 실행하세요.")

    def update_metrics(self):
        p = self.preview
        summary = p.report["summary"] if p else {}
        values = (f"{len(self.rows):,}개",f"{len(self.selected):,}개",
                  size(sum(self.rows[n].get("missing_bytes",0) for n in self.selected)),
                  size(summary["sweep_bytes"]+summary["refine_bytes"]) if p else "—",
                  size(summary.get("held_bytes")))
        for widget,value in zip(self.metrics,values):
            widget.configure(text=value)
        self.inspect_button.state(["!disabled" if self.selected else "disabled"])
        self.save_button.state(["disabled" if self.selected and not p else "!disabled"])
        self.live_button.state(["!disabled" if p and p.plan else "disabled"])
        self.export_button.state(["!disabled" if p and any(
            r["status"] in READY for r in p.report["files"]) else "disabled"])
        self.details_button.state(["!disabled" if p else "disabled"])
        self.budget_button.state(["!disabled" if p else "disabled"])
        self.pieces_button.state(["!disabled" if p else "disabled"])
        if p:
            counts = Counter(r["status"] for r in p.report["files"])
            self.outcome.configure(text=f"이미지 추출 가능 {sum(counts[k] for k in READY):,}개"
                                   f"   ·   기존 사본 일치 {sum(counts[k] for k in SAVED):,}개"
                                   f"   ·   미확인 사본 {counts['unverified_copy']:,}개")
        else:
            self.outcome.configure(text="선택 파일의 누락량과 실제 추가 읽기량은 다를 수 있습니다.")

    def inspect(self):
        names = set(self.selected)
        project = self.current
        self.preview = None
        self.update_metrics()
        complete_only = self.complete_only.get()
        self.run("사본과 진행표를 대조하는 중",lambda:project.preview(names,complete_only),self.reviewed)

    def reviewed(self, preview):
        self.preview = preview
        self.rows = dict(self.current.rows)
        for row in preview.report["files"]:
            name = row["name"]
            self.rows[name] = {**self.rows[name],**row}
        self.refresh()
        self.update_metrics()
        s = preview.report["summary"]
        diff = self.current.change_since(self.baseline,preview)
        delta = f"이전 대비 {diff:+,} B" if diff is not None else "대조 상세에서 근거를 확인하세요."
        self.say(f"첫 읽기 {s['sweep_bytes']:,} B   ·   정밀 읽기 {s['refine_bytes']:,} B"
                 f"   ·   보류 {s['held_bytes']:,} B   ·   경고 {len(s['warnings'])}건   ·   {delta}",
                 bool(s["warnings"]))

    def details(self):
        s = self.preview.report["summary"]
        lines = [f"{STATUS.get(k,k)}    {n:,}개" for k,n in s["statuses"].items()]
        if s["copy_checks"]:
            lines += ["","기존 사본 검사"]
            lines.extend(f"{LABELS.get(k,k)}    {n:,}건" for k,n in s["copy_checks"].items())
        if s["warnings"]:
            lines += ["","확인이 필요한 기록"]
            lines.extend("• "+WARNINGS.get(k,"기록 확인 필요") for k in s["warnings"])
        lines += ["","제안량은 중복 구간을 뺀 값입니다. 보류 구간은 읽지 않습니다."]
        messagebox.showinfo("대조 상세", "\n".join(lines),parent=self.root)

    def open_live(self):
        if self.busy or not self.preview or not self.preview.plan:
            return
        from live_window import LiveWindow
        self.live = LiveWindow(self)

    def open_budget(self):
        if self.busy or self.preview is None:
            return
        existing = getattr(self,"budget_window",None)
        if existing and existing.win.winfo_exists():
            existing.win.lift()
            return
        from budget_window import BudgetWindow
        self.budget_window = BudgetWindow(self)

    def choose_pieces(self):
        if self.busy or not self.preview:
            return
        target = filedialog.asksaveasfilename(parent=self.root,initialfile="Pieces",
            title="현재 이미지의 부분 파일과 비공개 색인을 저장할 새 폴더",confirmoverwrite=False)
        if target:
            project,preview = self.current,self.preview
            self.run("이미지에서 통합용 조각과 비공개 색인을 저장하는 중",
                     lambda:project.extract_pieces(target,preview),
                     lambda _:self.say("통합용 추출 완료 · 다른 사본도 별도 추출한 뒤 저장 자료 검토 → 사본 통합에서 비교하세요."))

    def choose_export(self):
        target = filedialog.asksaveasfilename(parent=self.root,title="추출할 새 폴더 이름 지정",
                                              initialfile="RecoveredFiles",confirmoverwrite=False)
        if target:
            self.export(target)

    def export(self,target):
        project,preview = self.current,self.preview
        def done(summary):
            counts = summary["statuses"]
            count = sum(counts.get(k,0) for k in READY)
            self.say(f"번호별 추출 {count:,}개   ·   원본 미검증 {counts.get('map_covered',0):,}개   ·   충돌 {counts.get('export_conflict',0):,}개"
                     "   ·   결과 폴더에서 비공개 report.json을 확인하세요.")
        self.run("선택한 파일 중 추출 가능한 사본을 새 폴더에 저장 중",
                 lambda:project.export(target,preview),done)

    def choose_save(self):
        target = filedialog.asksaveasfilename(parent=self.root,title="새 프로젝트 폴더 이름 지정",
                                              initialfile="RecoveryProject",confirmoverwrite=False)
        if target:
            self.save(target)

    def save(self, target):
        project,preview,names = self.current,self.preview,set(self.selected)
        def done(count):
            result = "읽기 계획 포함" if preview and preview.plan else "추가 읽기 계획 없음"
            self.say(f"비공개 프로젝트 저장 완료   ·   선택 {count:,}개   ·   {result}")
        self.run("입력 변경 여부 확인 및 새 프로젝트 저장 중",
                 lambda:project.save(target,names,preview),done)


def main():
    root = tk.Tk()
    Explorer(root)
    root.mainloop()


if __name__=="__main__":
    main()
