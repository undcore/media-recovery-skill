"""Tk owns all widgets. The worker only publishes the latest bounded snapshot."""
from math import ceil
import sys
from guided import PROFILES
from queue import Queue, Empty
from threading import Event, Thread
from time import perf_counter
import tkinter as tk
from tkinter import filedialog, ttk

from explorer import frame, label, button, size, worker, ERRORS, NAV, INK, WHITE, BG, MUTED, TEAL
from live import phase, recover
from meter import Meter

MESSAGES = dict(ERRORS, same_image="기준 사본과 다른 완전한 원시 이미지를 선택하세요.",
    gnu_required="Linux에서 GNU ddrescue와 일반 원시 이미지가 필요합니다.",
    gnu_failed="GNU ddrescue가 중단됐습니다. 저장 위치와 입력을 확인하세요.",
    conflicting_order="유형 우선과 역방향 중 하나만 선택하세요.", cancelled="시작 전 취소했습니다.", wrong_geometry="원본과 이미지 크기가 다릅니다.",
    storage_metadata_unavailable="읽기 전용으로 연결한 가상 디스크와 저장 위치를 확인하세요.",
    vhd_path_required="로컬 IMG, RAW, DD 또는 가상 디스크를 지정하세요.",
    source_not_read_only="읽기 전용으로 연결된 가상 디스크만 지원합니다.",
    job_mismatch="기존 복제본의 원본 또는 저장 파일이 다릅니다. 중단했습니다.",
    wrong_patch="프로젝트의 추가 복제 폴더를 사용하세요.", stale_patch="진행표가 변경됐습니다.",
    output_changed="저장한 데이터가 바뀌었습니다. 재개를 중단했습니다.",
    space="저장 공간 부족", error_limit="오류 한도 도달", slow_read="장시간 응답 지연",
    disconnected="연결 끊김", timeout="장치 시간 초과", device_changed="장치 변경",
    device_control_failed="장치 응답 중단",source_unavailable="원본 읽기 중단")


class LiveWindow:
    def __init__(self,app):
        self.app = app
        self.win = w = tk.Toplevel(app.root)
        w.title("Media Recovery   ·   선택 복구")
        w.geometry("880x742")
        w.minsize(820,715)
        w.configure(bg=BG)
        w.transient(app.root)
        w.protocol("WM_DELETE_WINDOW",self.close)
        self.running = False
        self.source = tk.StringVar()
        self.job = tk.StringVar(value=str(app.current.paths.get("patch","")))
        self.budget = tk.StringVar(value="60")
        self.approved = tk.BooleanVar()
        self.reverse = tk.BooleanVar()
        self.priority = tk.StringVar(value="작은 파일 우선")
        self.gnu = tk.BooleanVar()
        self.result = None
        self.controls = []
        head = frame(w,NAV,padx=22,pady=14)
        head.pack(fill="x")
        label(head,"선택 복구",20,WHITE,True).pack(side="left")
        label(head,"읽기 전용   /   IMG · RAW · DD · VHD · VHDX",13,"#81ebcf",True).pack(side="right")
        body = frame(w,BG,padx=20,pady=12)
        body.pack(fill="both",expand=True)
        self.summary = label(body,"",15,INK,True)
        self.summary.pack(fill="x",pady=(0,9))
        inputs = frame(body,padx=14,pady=10)
        inputs.pack(fill="x")
        inputs.columnconfigure(1,weight=1)
        for i,(name,var,cmd) in enumerate((("추가 원본",self.source,self.browse),
                                            ("추가 복제 폴더",self.job,self.destination))):
            label(inputs,name,13,MUTED).grid(row=i,column=0,sticky="w")
            entry = ttk.Entry(inputs,textvariable=var,show="•" if app.mask.get() else "")
            entry.grid(row=i,column=1,sticky="ew",padx=10,pady=3)
            pick = button(inputs,"찾기" if not i else "새 폴더",cmd)
            pick.grid(row=i,column=2)
            self.controls.extend([entry,pick])
        label(inputs,"시간 한도 (초)",13,MUTED).grid(row=2,column=0,sticky="w")
        limit = ttk.Entry(inputs,textvariable=self.budget,width=9)
        limit.grid(row=2,column=1,sticky="w",padx=10,pady=3)
        label(inputs,"현재 요청이 끝난 뒤 정지합니다.  1 ~ 86,400초",12,MUTED).grid(row=2,column=1,sticky="e")
        confirm = ttk.Checkbutton(inputs,variable=self.approved,
            text="같은 시점의 완전한 이미지 또는 읽기 전용 VHD와 별도 저장 위치를 확인했습니다.")
        confirm.grid(row=3,columnspan=3,sticky="w",pady=(7,1))
        reverse = ttk.Checkbutton(inputs,text="뒤쪽부터 읽기",variable=self.reverse)
        reverse.grid(row=3,column=2,sticky="e")
        self.controls.extend([limit,confirm,reverse])
        label(inputs,"읽기 순서",13,MUTED).grid(row=4,column=0,sticky="w")
        order = ttk.Combobox(inputs,textvariable=self.priority,state="readonly",
                             values=["작은 파일 우선",*PROFILES],width=16)
        order.grid(row=4,column=1,sticky="w",padx=10,pady=4)
        self.controls.append(order)
        if sys.platform.startswith("linux"):
            gnu = ttk.Checkbutton(inputs,text="GNU ddrescue 사용",variable=self.gnu)
            gnu.grid(row=4,column=1,sticky="e")
            self.controls.append(gnu)
        for var in (self.source,self.job,self.budget,self.reverse,self.priority,self.gnu):
            var.trace_add("write",lambda *_:self.approved.set(False))
        card = frame(body,padx=16,pady=12)
        card.pack(fill="x",pady=10)
        self.amount = label(card,"읽기 대기",18,TEAL,True)
        self.amount.pack(fill="x")
        self.bar = ttk.Progressbar(card,maximum=100)
        self.bar.pack(fill="x",pady=(8,5))
        self.strip = tk.Canvas(card,bg=WHITE,highlightthickness=0,height=19)
        self.strip.pack(fill="x",pady=3)
        label(card,"선택 구간 주소순   ·   회색 대기    초록 확보    주황 재검토    빨강 실패    /    혼합 칸은 오류 우선",
              12,MUTED).pack(fill="x")
        self.speed = tk.Canvas(card,bg=WHITE,highlightthickness=0,height=12)
        self.speed.pack(fill="x")
        label(card,"요청 응답 시간   ·   회색 대기    파랑 25ms 미만    청록 100ms 미만    주황 1초 미만    빨강 1초 이상",12,MUTED).pack(fill="x")
        self.stats = label(card,"",14,INK,True)
        self.stats.pack(fill="x",pady=(9,2))
        self.detail = label(card,"",13,MUTED)
        self.detail.pack(fill="x")
        self.times = label(card,"",12,MUTED,justify="left",height=2)
        self.times.pack(fill="x",pady=(4,0))
        actions = frame(body,BG)
        actions.pack(side="bottom",fill="x",pady=5)
        self.close_button = button(actions,"탐색기로",self.close)
        self.close_button.pack(side="left")
        self.start_button = button(actions,"복구 시작",self.start,True)
        self.start_button.pack(side="right")
        self.pause_button = button(actions,"일시정지",self.request_pause)
        self.pause_button.pack(side="right",padx=8)
        self.note = label(body,"",13,INK,True,wraplength=730,justify="left")
        self.note.pack(fill="x")
        self.note.configure(text="누락이 있는 원시 이미지는 추가 원본으로 쓰지 마세요. 읽기 순서는 선택한 파일에만 적용됩니다.")
        self.ready()
        w.grab_set()

    def browse(self):
        path = filedialog.askopenfilename(parent=self.win,filetypes=[("원시 이미지 또는 가상 디스크","*.img *.raw *.dd *.vhd *.vhdx")])
        if path:
            self.source.set(path)

    def destination(self):
        path = filedialog.asksaveasfilename(parent=self.win,initialfile="RecoveryPatch",
                                            title="새 폴더 이름 지정",confirmoverwrite=False)
        if path:
            self.job.set(path)

    def ready(self):
        self.running = self.app.busy = False
        self.approved.set(False)
        self.pause_button.state(["disabled"])
        self.close_button.state(["!disabled"])
        for widget in self.controls:
            widget.state(["!disabled"])
        preview = self.app.preview
        if not preview or not preview.plan:
            self.summary.configure(text="추가 읽기 제안 없음   ·   탐색기에서 결과와 보류 파일을 확인하세요.")
            self.start_button.configure(text="작업 종료")
            self.start_button.state(["disabled"])
            return
        refine,total = phase(preview)
        resume = "patch" in self.app.current.paths
        if resume:
            for widget in self.controls[2:4]:
                widget.state(["disabled"])
        action = "정밀 읽기" if refine else "재개" if resume else "복구 시작"
        self.start_button.configure(text=action)
        self.start_button.state(["!disabled"])
        self.summary.configure(text=f"선택 {len(preview.names):,}개    /    {action}   {size(total)}"
                               f"    /    보류 {size(preview.report['summary']['held_bytes'])}")

    def start(self):
        if self.running or not self.app.preview or not self.app.preview.plan:
            return
        seconds = self.budget.get().strip()
        if not self.approved.get() or not self.source.get() or not self.job.get():
            self.note.configure(text="원본과 저장 폴더를 지정하고 확인란을 선택하세요.")
            return
        if not seconds.isdecimal() or len(seconds)>5 or not 1<=int(seconds)<=86400:
            self.note.configure(text="시간 한도는 1 ~ 86,400초입니다.")
            return
        self.running = self.app.busy = True
        self.pause = Event()
        self.meter = Meter()
        self.result = self.last = None
        self.queue = Queue()
        self.frames = self.ui_seconds = 0
        args = (self.app.current,self.app.preview,self.source.get(),self.job.get(),
                int(seconds),self.approved.get(),self.pause,self.meter,self.reverse.get(),
                self.priority.get() if self.priority.get() in PROFILES else None,
                "gnu" if self.gnu.get() else "auto")
        for widget in self.controls+[self.start_button,self.close_button]:
            widget.state(["disabled"])
        self.start_button.configure(text="복구 중")
        self.pause_button.state(["!disabled"])
        self.bar["value"] = 0
        self.speed.delete("all")
        self.strip.delete("all")
        for widget in (self.stats,self.detail,self.times):
            widget.configure(text="")
        self.amount.configure(text="입력과 기존 저장 기록 확인 중")
        self.note.configure(text="일시정지 시 현재 요청을 마치고 기록을 저장합니다. 강제 종료하지 마세요.")
        Thread(target=worker,args=(self.queue,lambda:recover(*args)),daemon=False).start()
        self.win.after(40,self.poll)

    def request_pause(self):
        if self.running:
            self.pause.set()
            self.pause_button.state(["disabled"])
            self.note.configure(text="일시정지 요청됨   ·   현재 요청 반환 및 진행표 저장 대기 중")

    def poll(self):
        snap = self.meter.latest
        if snap and (snap is not self.last or snap["waiting"] is not None):
            self.render(snap)
        if self.meter.result is not None:
            self.pause_button.state(["disabled"])
            self.note.configure(text="저장 기록과 선택한 파일을 다시 대조하고 있습니다.")
        try:
            ok,data = self.queue.get_nowait()
        except Empty:
            self.win.after(50,self.poll)
            return
        if not ok:
            self.ready()
            self.note.configure(text=MESSAGES.get(data,"중단했습니다. 저장 기록과 입력 상태를 다시 확인하세요."))
            return
        project,preview,self.result = data
        self.render(self.meter.latest)
        app = self.app
        if app.pending_search is not None:
            app.root.after_cancel(app.pending_search)
        app.restore = list(preview.names)
        app.paths["patch"].set(str(project.paths["patch"]))
        app.paired.set(True)
        app.show(project)
        app.reviewed(preview)
        self.ready()
        reason = self.result["status"]
        note = ("이번 구간 확보 완료" if self.result["pass_complete"] else
                "일시정지 완료" if reason=="paused" else
                "미확보 구간이 남았습니다" if reason=="partial" else MESSAGES.get(reason,"안전 중단"))
        counts = preview.report["summary"]["statuses"]
        conflict = counts.get("hash_conflict",0)+counts.get("image_conflict",0)
        unverified = counts.get("map_covered",0)+counts.get("saved_matches_image",0)
        self.note.configure(text=f"{note}   ·   원본 미검증 {unverified}개   ·   충돌 {conflict}개   ·   대조 상세를 확인하세요.")
        app.say(self.note.cget("text"))

    def render(self,s):
        start = perf_counter()
        self.last = s
        self.frames += 1
        wait = start-s["waiting"] if s["waiting"] is not None else 0
        elapsed = s["elapsed"]+wait
        done,total = s["good"]+s["failed"],s["total"]
        rate = s["good"]/max(elapsed,1e-6)
        eta = f"약 {ceil((total-done)*elapsed/done):,}초" if done else "계산 중"
        self.bar["value"] = 100*done/total
        self.amount.configure(text=f"이번 단계 처리 {100*done/total:.1f}%    ·    확보 {size(s['good'])} / {size(total)}"
                              f"    ·    실패·보류 {size(s['failed'])}")
        self.stats.configure(text=f"평균 확보 {size(int(rate))}/s    ·    경과 {elapsed:.1f}초    ·    남은 시간 {eta}"
                             f"    ·    요청 {s['requests']:,}회    ·    오류 {s['errors']:,}회")
        activity = f"읽는 중  LBA {s['lba']:,}   ({wait:.1f}초)" if s["waiting"] else "요청 대기 또는 완료"
        self.detail.configure(text=f"{activity}    ·    진행표에 저장된 신규 확보량 {size(s['saved'])}")
        c = s["cost"]
        self.times.configure(text=f"읽기 호출 {c.get('read',0)+wait:.3f}초    ·    쓰기 {c.get('write',0):.3f}초"
                             f"    ·    이미지 동기화 {c.get('flush',0):.3f}초\n"
                             f"해시 {c.get('hash',0):.3f}초    ·    진행표 생성·저장 {c.get('map',0)+c.get('sync',0):.3f}초"
                             f"    ·    여유 공간 확인 {c.get('space',0):.3f}초")
        self.strip.delete("all")
        dx = self.strip.winfo_width()/len(s["tiles"])
        for i,state in enumerate(s["tiles"]):
            self.strip.create_rectangle(i*dx,1,(i+1)*dx-1,18,outline="",
                                        fill=("#d5e1e9","#008776","#e6962c","#c94444")[state])
        self.speed.delete("all")
        for i,state in enumerate(s["latency"]):
            self.speed.create_rectangle(i*dx,0,(i+1)*dx-1,11,outline="",
                                        fill=("#d5e1e9","#4180bc","#008776","#e6962c","#c94444")[state])
        self.ui_seconds += perf_counter()-start

    def close(self):
        if self.running:
            self.request_pause()
        else:
            self.win.destroy()
