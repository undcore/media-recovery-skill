"""Explicit, bounded whole-disk imaging. No enumeration or source state changes."""
from dataclasses import dataclass
from queue import Queue, Empty
from threading import Thread, Event
import shutil
import secrets
import tkinter as tk
from tkinter import ttk, filedialog

from device import guard, RESERVE
from explorer import frame, label, button, worker, size, NAV, WHITE, BG, INK, TEAL, MUTED
from history import checksum
from rescue import digest, encode
from meter import Meter
from project import local
from triage import check
from windows import execute, Spans
from win_disk import WindowsDisk


def binding(disk):
    return digest(encode(["whole-imaging-v1",disk.key]))


MODES = ("새 이미지","중단 지점 재개","보류 구간 정밀 읽기")


@dataclass(frozen=True)
class Review:
    disk: object
    mode: str
    seconds: int
    previous: str | None
    challenge: str
    free: int


def inspect(number, directory, mode, seconds, stable):
    guard(stable,"stop_physical")
    guard(number.isascii() and number.isdecimal() and len(number)<=5,"invalid_disk_number")
    guard(mode in MODES and seconds.isascii() and seconds.isdecimal()
          and len(seconds)<=4 and 1<=int(seconds)<=3600,"invalid_budget")
    job = local(directory)
    disk = WindowsDisk(job,number=int(number))
    prior = None
    free = shutil.disk_usage(job.parent).free
    if mode==MODES[0]:
        guard(not job.exists(),"existing_output")
        guard(free>=disk.size+RESERVE,"space")
    else:
        check(job,directory=True)
        file = job/"progress.map"
        guard(check(file).st_size<RESERVE and check(job/"recovered.img").st_size==disk.size,
              "wrong_image")
        with file.open("rb") as stream:
            head = stream.readline(1024)
        guard(head.startswith(b"# windows-v1 ") and ("base="+binding(disk)).encode() in head.split(),"wrong_image")
        prior = checksum(file)
    return Review(disk,mode,int(seconds),prior,secrets.token_hex(3).upper(),free)


def run(review,code,approved,stop,meter):
    guard(approved and code==review.challenge,"review_required")
    disk = review.disk
    guard(not stop.is_set(),"cancelled")
    return execute(disk,disk.token,True,wanted=Spans([(0,disk.size)]),
                   resume=review.previous is not None,refine=review.mode==MODES[2],
                   base_id=binding(disk),expected_map=review.previous,seconds=review.seconds,
                   stopped=stop.is_set,meter=meter)


ERRORS = {
    "stop_physical":"위험 증상이 있거나 불확실하면 중단하고 전문 진단을 받으세요.",
    "invalid_disk_number":"Windows 디스크 번호를 숫자로 입력하세요.",
    "invalid_budget":"시간은 1~3,600초입니다.",
    "source_not_read_only":"읽기 전용이 확인되지 않았습니다. 복제 차단.",
    "source_not_offline":"오프라인 상태가 확인되지 않았습니다. 복제 차단.",
    "protected_disk":"부팅·시스템·클러스터 디스크는 차단됩니다.",
    "same_disk":"원본과 다른 물리 디스크의 NTFS 위치를 지정하세요.",
    "unsupported_topology":"USB 또는 SATA 원본과 별도 USB·SATA·NVMe 목적지만 지원합니다.",
    "unstable_identity":"장치 식별 정보가 불충분해 복제를 차단했습니다.",
    "space":"저장 공간이 부족합니다. 새 작업에는 원본 용량과 여유 공간이 필요합니다.",
    "destination_not_ready":"별도의 쓰기 가능한 NTFS 위치가 필요합니다.",
    "wrong_image":"이 장치에서 원본 복제로 생성한 작업 폴더인지 확인하세요.",
    "existing_output":"새 이미지에는 아직 존재하지 않는 폴더가 필요합니다.",
    "finish_selection_first":"첫 읽기를 먼저 마치세요.",
    "no_matching_work":"이 단계에 남은 구간이 없습니다.",
    "job_mismatch":"원본 또는 저장 이미지가 이전 작업과 다릅니다.",
    "output_changed":"저장한 이미지의 해시가 다릅니다. 중단했습니다.",
    "review_required":"점검 후 확인란을 선택하고 일회용 확인 코드를 입력하세요.",
    "bad_path":"로컬 NTFS의 새 폴더 또는 재개할 작업 폴더를 지정하세요.",
    "read_handle_unavailable":"읽기 권한을 확인하세요. 자동 권한 상승은 하지 않습니다.",
    "cancelled":"읽기 전 취소했습니다.",
    "partial":"미확보 구간이 남아 있습니다.",
    "paused":"일시정지했습니다. 안전 점검 후 재개할 수 있습니다.",
    "finished":"이미지 확보 완료. 파일별 무결성은 별도 확인이 필요합니다."
}


class ImagingWindow:
    def __init__(self,app):
        self.app = app
        self.win = w = tk.Toplevel(app.root)
        w.transient(app.root)
        w.title("Media Recovery  ·  원본 보호 복제")
        w.geometry("860x665")
        w.minsize(800,635)
        w.configure(bg=BG)
        w.protocol("WM_DELETE_WINDOW",self.close)
        self.review = self.output = None
        self.running = False
        head = frame(w,NAV,padx=20,pady=14)
        head.pack(fill="x")
        label(head,"HDD · USB 원본 복제",20,WHITE,True).pack(side="left")
        label(head,"Windows x64   /   전체 디스크 → 별도 이미지",13,"#81ebcf").pack(side="right")
        body = frame(w,BG,padx=20,pady=12)
        body.pack(fill="both",expand=True)
        label(body,"위험 신호가 있으면 점검도 시작하지 마세요.",16,"#a52d23",True).pack(anchor="w")
        label(body,"긁힘·반복 클릭, 충격·침수, 발열·타는 냄새, 용량 변화, 반복 연결 끊김은 전문 진단이 필요합니다.",
              13,INK).pack(anchor="w",pady=4)
        self.stable = tk.BooleanVar()
        self.approved = tk.BooleanVar()
        self.number,self.job,self.seconds,self.code = [tk.StringVar() for _ in range(4)]
        self.seconds.set("60")
        self.mode = tk.StringVar(value=MODES[0])
        self.controls = []
        def control(widget):
            self.controls.append(widget)
            return widget
        control(ttk.Checkbutton(body,text="위 위험 신호가 없고 읽기 위험을 이해했습니다. 원본은 이미 오프라인·읽기 전용입니다.",
                                variable=self.stable)).pack(anchor="w",pady=6)
        opts = frame(body,padx=12,pady=10)
        opts.pack(fill="x")
        opts.columnconfigure(3,weight=1)
        for i,(title,var) in enumerate((("원본 디스크 번호",self.number),("제한 (초)",self.seconds))):
            label(opts,title).grid(row=0,column=2*i,sticky="w")
            control(ttk.Entry(opts,width=8,textvariable=var)).grid(row=0,column=2*i+1,padx=8,sticky="w")
        control(ttk.Combobox(opts,textvariable=self.mode,values=MODES,state="readonly",width=21)).grid(row=0,column=4)
        label(opts,"저장 작업 폴더").grid(row=1,column=0,pady=10)
        control(ttk.Entry(opts,textvariable=self.job,show="•" if app.mask.get() else "")).grid(
            row=1,column=1,columnspan=3,sticky="ew",padx=8)
        control(button(opts,"위치 선택",self.browse)).grid(row=1,column=4,sticky="ew")
        self.inspect_button = control(button(opts,"안전 점검",self.prepare,True))
        self.inspect_button.grid(row=2,column=4,sticky="ew")
        label(opts,"자동 검색·상태 변경·원본 쓰기 없음   /   별도 NTFS 디스크 필요",12,MUTED).grid(
            row=2,column=0,columnspan=4,sticky="w")
        self.identity = label(body,"",14,TEAL,True,height=2,justify="left")
        self.identity.pack(fill="x",pady=7)
        card = frame(body,padx=12,pady=9)
        card.pack(fill="x")
        control(ttk.Checkbutton(card,text="원본의 모델·용량과 저장 디스크를 대조했습니다. 이번 단계의 읽기를 승인합니다.",
                                variable=self.approved)).pack(anchor="w")
        line = frame(card)
        line.pack(fill="x",pady=5)
        label(line,"확인 코드").pack(side="left")
        control(ttk.Entry(line,textvariable=self.code,width=12)).pack(side="left",padx=10)
        self.go = control(button(line,"복제 시작",self.start,True))
        self.go.pack(side="right")
        self.pause = button(line,"일시정지",self.stop)
        self.pause.pack(side="right",padx=6)
        self.pause.state(["disabled"])
        self.bar = ttk.Progressbar(body,maximum=100)
        self.bar.pack(fill="x",pady=(14,5))
        self.progress = label(body,"",14,INK,True)
        self.progress.pack(fill="x")
        self.note = label(body,"",13,MUTED,wraplength=740,justify="left")
        self.note.pack(fill="x",pady=7)
        footer = frame(body,BG)
        footer.pack(side="bottom",fill="x")
        control(button(footer,"닫기",self.close)).pack(side="left")
        self.open = button(footer,"저장한 이미지에서 파일 찾기",self.browse_image)
        self.open.pack(side="right")
        for var in (self.stable,self.job,self.number,self.mode,self.seconds):
            var.trace_add("write",self.reset)
        self.reset()
        w.grab_set()

    def reset(self,*_):
        self.review = self.output = None
        self.result = None
        self.go.state(["disabled"])
        self.open.state(["disabled"])
        self.approved.set(False)
        self.code.set("")
        self.identity.configure(text="점검 전에는 원본을 조회하지 않습니다.")
        self.note.configure(text="기존 이미지가 있다면 먼저 사본에서 파일을 확인하세요.")
        self.progress.configure(text="")
        self.bar["value"] = 0

    def browse(self):
        if self.mode.get()==MODES[0]:
            path = filedialog.asksaveasfilename(parent=self.win,initialfile="DiskImage",
                                                  title="새 작업 폴더 이름",confirmoverwrite=False)
        else:
            path = filedialog.askdirectory(parent=self.win,title="기존 복제 작업 폴더")
        if path:
            self.job.set(path)

    def prepare(self):
        if self.running:
            return
        self.reset()
        args = self.number.get(),self.job.get(),self.mode.get(),self.seconds.get(),self.stable.get()
        self.launch(lambda:inspect(*args),True)

    def start(self):
        if self.running or not self.review:
            return
        if not self.approved.get() or self.code.get().strip()!=self.review.challenge:
            self.note.configure(text=ERRORS["review_required"])
            return
        review = self.review
        self.review = None
        self.go.state(["disabled"])
        self.launch(lambda:run(review,review.challenge,True,self.event,self.meter),False)

    def launch(self,fn,checking):
        self.running = self.app.busy = True
        self.event,self.meter,self.queue = Event(),Meter(),Queue()
        for c in self.controls:
            c.state(["disabled"])
        if not checking:
            self.pause.state(["!disabled"])
        self.note.configure(text="장치와 저장 위치 확인 중" if checking else
                            "재확인 및 복제 중   ·   제한 시간과 정지는 현재 요청이 반환된 뒤 적용됩니다.")
        Thread(target=worker,args=(self.queue,fn),daemon=False).start()
        self.win.after(60,self.poll,checking)

    def poll(self,checking):
        s = self.meter.latest
        if s:
            self.bar["value"] = 100*(s["good"]+s["failed"])/s["total"]
            self.progress.configure(text=f"이번 단계 확보 {size(s['good'])} / {size(s['total'])}    ·    "
                                    f"진행표 저장 {size(s['saved'])}    ·    오류 {s['errors']}회")
        try:
            ok,data = self.queue.get_nowait()
        except Empty:
            self.win.after(80,self.poll,checking)
            return
        self.running = self.app.busy = False
        self.pause.state(["disabled"])
        for c in self.controls:
            c.state(["!disabled"])
        self.go.state(["disabled"])
        self.approved.set(False)
        self.code.set("")
        if not ok:
            self.note.configure(text=ERRORS.get(data,"장치·저장 위치·권한 또는 기록을 확인하세요. 작업 중단."))
        elif checking:
            self.review = data
            d = data.disk
            self.identity.configure(text=f"원본 #{d.meta['number']}   {str(d.meta['model'])[:28]}   {size(d.size)}"
                                    f"   /   저장 #{d.meta['destination']}   여유 {size(data.free)}\n"
                                    f"논리 섹터 {d.unit:,} B    ·    장치 지문 {d.key[:8]}    ·    확인 코드 {data.challenge}")
            self.note.configure(text="정밀 읽기는 이전에 보류한 영역에 추가 부하를 줍니다. 자동으로 실행하지 않습니다.")
            self.go.state(["!disabled"])
        else:
            self.result = data
            self.output = self.job.get()
            self.open.state(["!disabled"])
            self.note.configure(text=ERRORS.get(data["status"],"오류 또는 장치 상태 변화로 중단했습니다. 재시도 전 진단하세요."))
            self.identity.configure(text=f"누적 확보 {size(data['finished_bytes'])}    /    전체 미확보 {size(data['selected_pending'])}")

    def stop(self):
        if self.running:
            self.event.set()
            self.pause.state(["disabled"])
            self.note.configure(text="정지 요청됨   ·   응답과 저장 완료까지 기다리세요.")

    def close(self):
        if self.running:
            self.stop()
        else:
            self.win.destroy()

    def browse_image(self):
        if self.running or not self.output:
            return
        job = local(self.output)
        self.win.destroy()
        self.app.form()
        self.app.paths["image"].set(str(job/"recovered.img"))
        self.app.paths["table"].set(str(job/"progress.map"))
        self.app.unit.set(str(self.meter.disk.unit))
        self.app.say("저장한 이미지와 진행표를 연결했습니다. 볼륨 시작 위치를 확인하고 파일 목록을 여세요.")
