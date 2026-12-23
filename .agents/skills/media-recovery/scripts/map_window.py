"""Offline map with explicit handoff to the separate recovery dialog."""
from bisect import bisect_right
import tkinter as tk
from tkinter import ttk

from sector_map import cells, plan_spans
from windows import Spans

COLORS = {"base":"#399b8d","patch":"#378ad2","unknown":"#b8c7d4",
          "deferred":"#e99a36","bad":"#d34b4b"}
KEYS = {"base":"기존 확보","patch":"추가 확보","unknown":"미확인",
        "deferred":"처리 중단","bad":"읽기 실패"}
KINDS = {"data":"일반","resident":"MFT 내부","packed":"압축 단위"}
MODES = {"전체 파일":"all","미확보 포함":"missing","실패 포함":"bad"}
REASONS = {"empty":"빈 파일","resident":"위치가 확인되지 않은 MFT 내부 파일",
           "sparse":"전체 희소 영역","ambiguous":"중복 경로"}
COLS, ROWS, PAGE = 64,14,250


def intersects(spans,a,b):
    return spans.before(b)>spans.before(a)


class MapWindow:
    def __init__(self, app, name=None):
        from explorer import frame,label,button,clean,size,NAV,INK,MUTED,TEAL,BG,WHITE
        self.app = app
        self.index = app.current.map
        self.unit = self.index.unit
        self.stop = self.index.sectors
        self.plan = plan_spans(app.preview)
        self.focused = None
        self.overlay = Spans([])
        self.ids = {n:i for i,n in enumerate(app.rows,1)}
        self.title = lambda n: f"파일 {self.ids[n]:05}" if app.mask.get() else clean(n)
        self.win = w = tk.Toplevel(app.root)
        w.title("Media Recovery   ·   디스크 지도")
        w.geometry("1110x790")
        w.minsize(980,700)
        w.configure(bg=BG)
        w.transient(app.root)
        w.bind("<Escape>",lambda e:w.destroy())
        head = frame(w,NAV,padx=18,pady=10)
        head.pack(fill="x")
        label(head,"디스크 지도",19,WHITE,True).pack(side="left")
        label(head,f'    {app.current.summary["filesystem"]}   /   {size(self.index.size)}'
                   f'   /   {self.unit:,} B 섹터',13,"#b6d3e2").pack(side="left")
        label(head,"이미지 기준  ·  읽기 전용",13,"#89e8ce",True).pack(side="right")
        body = frame(w,BG)
        body.pack(fill="both",expand=True,padx=15,pady=10)
        bar = frame(body,BG)
        bar.pack(fill="x")
        for text,cmd in (("전체",self.reset),("파일 범위",self.fit),("확대",self.zoom_in),
                         ("축소",self.zoom_out),("다음 실패",self.next_bad)):
            b = button(bar,text,cmd)
            b.configure(width=9)
            b.pack(side="left",padx=(0,5))
        button(bar,"이동",self.jump,True).pack(side="right")
        self.lba = tk.StringVar()
        entry = ttk.Entry(bar,width=16,textvariable=self.lba)
        entry.pack(side="right",padx=7)
        entry.bind("<Return>",lambda _:self.jump())
        label(bar,"섹터 번호 (LBA)",12,MUTED).pack(side="right")

        legend = frame(body,BG,pady=6)
        legend.pack(fill="x")
        for k,v in KEYS.items():
            label(legend,"■",16,COLORS[k]).pack(side="left")
            label(legend,v,12,INK).pack(side="left",padx=(2,13))
        label(legend,"▣ 파일 위치",13,INK,True).pack(side="left")
        label(legend,"   ▬ 읽기 제안",13,"#6631b2",True).pack(side="left")
        self.scale = label(legend,"",12,MUTED)
        self.scale.pack(side="right")
        self.grid = tk.Canvas(body,height=208,bg=WHITE,highlightthickness=0)
        self.grid.pack(fill="x")
        self.grid.bind("<Configure>",lambda _:self.paint())
        self.grid.bind("<Button-1>",self.click)
        self.grid.bind("<Double-1>",lambda _:self.zoom_in())
        self.grid.bind("<MouseWheel>",lambda e:self.zoom_in() if e.delta>0 else self.zoom_out())
        self.info = label(body,"",13,INK,True)
        self.info.pack(fill="x",pady=(7,1))
        self.stats = label(body,"",12,MUTED)
        self.stats.pack(fill="x",pady=(0,7))
        panes = frame(body,BG)
        panes.pack(fill="both",expand=True)
        panes.columnconfigure(0,weight=1,uniform="pane")
        panes.columnconfigure(1,weight=1,uniform="pane")
        panes.rowconfigure(0,weight=1)
        left,right = frame(panes),frame(panes)
        left.grid(row=0,column=0,sticky="nsew",padx=(0,5))
        right.grid(row=0,column=1,sticky="nsew",padx=(5,0))
        strip = frame(left,padx=8,pady=4)
        strip.pack(fill="x")
        self.counter = label(strip,"",13,TEAL,True)
        self.counter.pack(side="left")
        self.mode = tk.StringVar(value="전체 파일")
        box = ttk.Combobox(strip,state="readonly",textvariable=self.mode,values=list(MODES),width=13)
        box.pack(side="right")
        self.mode.trace_add("write",lambda *_:self.select(*self.selected))
        def pager(parent,side):
            buttons = frame(parent)
            buttons.pack(side="right")
            for title,d in (("‹",-1),("›",1)):
                move = button(buttons,title,lambda n=d:self.page(side,n))
                move.configure(width=2,padding=(4,3))
                move.pack(side="left")
        pager(strip,"links")
        title = frame(right,padx=6,pady=4)
        title.pack(fill="x")
        pager(title,"parts")
        self.caption = label(title,"파일을 선택하면 위치를 표시합니다.",13,TEAL,True,padx=3,pady=5)
        self.caption.pack(fill="x")
        self.listing = self.table(left,[("경로",215),("미확보 B",101),("실패 B",92)])
        self.parts = self.table(right,[("시작 LBA",94),("끝 LBA",94),("길이 B",88),("파일 위치 B",97),("유형",79)])
        self.listing.bind("<<TreeviewSelect>>",self.pick)
        self.listing.bind("<Double-1>",lambda _:self.fit())
        self.parts.bind("<Double-1>",self.part)
        self.parts.bind("<Return>",self.part)
        note = frame(body,BG)
        note.pack(fill="x",pady=(9,0))
        button(note,"탐색기에서 보기",self.reveal,True).pack(side="right")
        if app.preview and app.preview.plan:
            self.live_button = button(note,f"대조한 {len(app.preview.names)}개 선택 복구",self.recover)
            self.live_button.pack(side="right",padx=6)
        button(note,"이 파일 선택",self.add).pack(side="right")
        label(note,"두 번 클릭하여 확대  ·  연결된 파일이 없어도 빈 공간이 아닐 수 있습니다.",
              12,MUTED).pack(side="left")
        self.view = (0,self.stop)
        self.selected = (0,min(self.stop,1))
        self.links = {}
        self.sorted_names = []
        self.extents = ()
        self.first_name = self.first_part = 0
        self.names = {}
        self.runs = {}
        if name:
            self.focus(name)
            self.fit()
        else:
            self.reset()
        w.grab_set()

    @staticmethod
    def table(parent,columns):
        from explorer import Explorer
        tree = ttk.Treeview(parent,columns=[k for k,_ in columns],show="headings",
                            selectmode="browse",height=3)
        for i,(key,n) in enumerate(columns):
            tree.column(key,width=n,minwidth=54,stretch=i==0,
                        anchor="w" if key in ("경로","유형") else "e")
            tree.heading(key,text=key)
        Explorer.scroll(parent,tree)
        return tree

    def paint(self):
        g = self.grid
        g.delete("all")
        self.dx = max(1,g.winfo_width())/COLS
        self.dy = max(1,g.winfo_height())/ROWS
        left,right = self.view
        self.edges = cells(left,right,COLS*ROWS)
        per = (right-left+len(self.edges)-2)//(len(self.edges)-1)
        self.scale.configure(text=f"LBA {left:,}–{right-1:,}   ·   칸당 최대 {per:,}섹터")
        self.tiles = []
        for i,(p,q) in enumerate(zip(self.edges,self.edges[1:])):
            a,b = p*self.unit,q*self.unit
            counts = self.index.stats(a,b)
            key = next(k for k in ("bad","deferred","unknown","patch","base") if counts[k])
            hit = intersects(self.overlay,a,b)
            plan = intersects(self.plan,a,b)
            self.tiles.append((key,hit,plan))
            x,y = (i%COLS)*self.dx,(i//COLS)*self.dy
            r,t = x+self.dx-1,y+self.dy-1
            g.create_rectangle(x,y,r,t,fill=COLORS[key],outline="#092b48" if hit else "",width=2)
            if plan:
                g.create_line(x+2,t-2,r-2,t-2,fill="#6525b2",width=3)
            if p<self.selected[1] and q>self.selected[0]:
                g.create_rectangle(x+2,y+2,r-2,t-2,outline="#fff",width=2)

    def click(self,e):
        col,row = int(e.x//self.dx),int(e.y//self.dy)
        i = row*COLS+col
        if 0<=col<COLS and 0<=row<ROWS and i+1<len(self.edges):
            self.select(self.edges[i],self.edges[i+1],True)

    def select(self,p,q,follow=False):
        self.selected = p,q
        self.lba.set(str(p))
        a,b = p*self.unit,q*self.unit
        s = self.index.stats(a,b)
        proposed = self.plan.before(b)-self.plan.before(a)
        self.links = self.index.links(a,b,MODES[self.mode.get()])
        self.info.configure(text=f"선택 LBA {p:,}–{q-1:,}    /    {b-a:,} B"
                            f"    ·    읽기 제안 {proposed:,} B    ·    생략된 메타데이터 {self.app.current.summary['metadata_skipped']:,}건")
        self.stats.configure(text="       ".join(f"{KEYS[k]}  {s[k]:,} B" for k in KEYS))
        self.sorted_names = sorted(self.links,key=lambda n:(-self.links[n][2],-self.links[n][1],n))
        self.first_name = 0
        self.show_links()
        if follow:
            self.focus(self.sorted_names[0] if self.sorted_names else None)
        else:
            self.paint()

    def page(self,side,delta):
        if side=="links":
            start = self.first_name+delta*PAGE
            if 0<=start<len(self.sorted_names):
                self.first_name = start
                self.show_links()
        else:
            start = self.first_part+delta*PAGE
            if 0<=start<len(self.extents):
                self.first_part = start
                self.show_parts()

    def show_links(self):
        start,total = self.first_name,len(self.sorted_names)
        label = "연결 파일 없음" if not total else f"연결 {total:,}개"
        if total>PAGE:
            label += f"  ·  {start//PAGE+1}/{(total+PAGE-1)//PAGE}"
        self.counter.configure(text=label)
        self.listing.delete(*self.listing.get_children())
        self.names = {}
        for name in self.sorted_names[start:start+PAGE]:
            _,lost,bad = self.links[name]
            iid = self.listing.insert("","end",values=(self.title(name),f"{lost:,}",f"{bad:,}"))
            self.names[iid] = name

    def focus(self,name):
        self.focused = name
        self.overlay = self.index.extent_bytes(name)
        self.extents = self.index.by_name.get(name,())
        self.first_part = 0
        self.show_parts()
        self.paint()

    def show_parts(self):
        name = self.focused
        self.parts.delete(*self.parts.get_children())
        self.runs = {}
        if not name:
            self.caption.configure(text="이 칸에서 연결된 파일을 찾지 못했습니다.")
            return
        start = self.first_part
        for e in self.extents[start:start+PAGE]:
            values = (f"{e.start//self.unit:,}",f"{(e.end-1)//self.unit:,}",
                      f"{e.end-e.start:,}",f"{e.logical:,}",KINDS[e.kind])
            self.runs[self.parts.insert("","end",values=values)] = e
        reason = REASONS.get(self.index.unlocated.get(name),f"{len(self.extents):,}구간")
        if len(self.extents)>PAGE:
            reason += f"  {start//PAGE+1}/{(len(self.extents)+PAGE-1)//PAGE}"
        self.caption.configure(text=f"{reason}   ·   {self.title(name)}")

    def pick(self,event=None):
        ids = self.listing.selection()
        if ids and ids[0] in self.names:
            self.focus(self.names[ids[0]])

    def part(self,event=None):
        ids = self.parts.selection()
        if ids and ids[0] in self.runs:
            e = self.runs[ids[0]]
            self.frame(e.start//self.unit,(e.end-1)//self.unit+1)

    def frame(self,p,q,follow=False):
        width = min(self.stop,max(COLS*ROWS,2*(q-p)))
        start = max(0,min(self.stop-width,(p+q-width)//2))
        self.view = (start,start+width)
        self.select(p,q,follow)

    def fit(self):
        if self.overlay.edges:
            self.frame(self.overlay.edges[0]//self.unit,(self.overlay.edges[-1]-1)//self.unit+1)
        else:
            self.reset()

    def reset(self):
        self.view = (0,self.stop)
        self.select(0,max(1,self.stop//(ROWS*COLS)))

    def zoom_in(self):
        a,b = self.view
        p,q = self.selected
        center = (p+q-1)//2
        span = min(b-a,max(COLS*ROWS,(b-a)//8))
        start = max(a,min(center-span//2,b-span))
        self.view = (start,start+span)
        self.select(center,center+1)

    def zoom_out(self):
        a,b = self.view
        span = min(self.stop,(b-a)*8)
        start = max(0,min(self.stop-span,(a+b-span)//2))
        self.view = (start,start+span)
        self.paint()

    def jump(self):
        text = self.lba.get().strip()
        if not text.isdecimal() or len(text)>20 or int(text)>=self.stop:
            self.info.configure(text=f"0부터 {self.stop-1:,} 사이의 섹터 번호를 입력하세요.")
            return
        p = int(text)
        self.frame(p,p+1,True)

    def next_bad(self):
        edges = self.index.bad.edges
        if not edges:
            self.info.configure(text="진행표에 읽기 실패로 기록된 구간이 없습니다.")
            return
        i = bisect_right(edges,self.selected[0]*self.unit)
        i = (i+i%2)%len(edges)
        self.frame(edges[i]//self.unit,edges[i+1]//self.unit,True)

    def recover(self):
        self.win.destroy()
        self.app.open_live()

    def add(self):
        if self.focused and self.app.rows[self.focused]["status"]!="ambiguous":
            self.app.change(self.app.selected|{self.focused})
            self.reveal()

    def reveal(self):
        if self.focused:
            self.win.destroy()
            self.app.reveal(self.focused)
