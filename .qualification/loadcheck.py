"""Offline application on synthetic data. Inject delayed writes, scheduler and RAM contention."""
from pathlib import Path
import asyncio,json,multiprocessing as mp,os,sys,tempfile,time
from energymanager.service import Application
from energymanager.domain import Policy
from energymanager.store import Store
from energymanager.publication import check_execution_context
from energymanager.v6.transport import peak_resident_bytes
 

def resident(pid):
    if sys.platform=="win32":
        from qualify import resident as windows
        return windows(pid)
    try:return int(Path(f"/proc/{pid}/statm").read_text().split()[1])*os.sysconf("SC_PAGE_SIZE")
    except (OSError,IndexError):return 0

def contend(stop,ready):
    if os.environ.get("BACKGROUND_MIB")=="0":
        ready.set()
        stop.wait()
        return
    pressure=bytearray(int(os.environ.get("BACKGROUND_MIB","256"))*1024**2)
    for i in range(0,len(pressure),4096):pressure[i]=1
    ready.set()
    while not stop.is_set():
        start=time.process_time()
        while time.process_time()-start<.025:
            sum(pressure[::65536])
        stop.wait(.025)

def cgroup():
    if sys.platform!='linux':return {}
    return {f:Path('/sys/fs/cgroup',f).read_text().strip() for f in ('memory.max','memory.peak','memory.events','cpu.max','cpu.stat','memory.current')}

async def run(folder):
    db=Store(Path(folder)/"fixture.db")
    app=Application(db,policy=Policy(planning_budget_seconds=60))
    assert app.demo and not app.live_ha
    report=dict(before=cgroup(),platform=sys.platform,python=sys.version,background_mib=int(os.environ.get("BACKGROUND_MIB","256")),activations=[],delay=[],cancel=[],ticks=[],max_joint_rss=0,samples=0)
    start=time.monotonic()
    def elapsed():return time.monotonic()-start
    queue=asyncio.Queue()
    original=app.plan_recovery.accepted
    def accept(plan):
        original(plan)
        queue.put_nowait(plan)
    app.plan_recovery.accepted=accept
    oldtick=app.controller.tick
    def tick(*args,**kw):
        t=elapsed()
        result=oldtick(*args,**kw)
        report["ticks"].append([t,elapsed()-t])
        return result
    app.controller.tick=tick
    for name in ('record_admission','activate_admission'):
        def delayed(*args,fn=getattr(db,name),key=name,**kw):
            t=elapsed()
            time.sleep(.25)
            result=fn(*args,**kw)
            report['delay'].append([key,t,elapsed()-t])
            return result
        setattr(db,name,delayed)
    beats=[]
    async def sample():
        while True:
            beats.append(elapsed())
            ids=[os.getpid()]+[child.pid for child in mp.active_children()]
            sizes=[resident(pid) for pid in ids]
            if sum(sizes)>report['max_joint_rss']:
                report.update(max_joint_rss=sum(sizes),simultaneous=sizes)
            report['samples']+=1
            await asyncio.sleep(.05)
    monitor=asyncio.create_task(sample())
    runtime=app.engine.runtime
    original_run=runtime.diagnostics.run
    begun=asyncio.Event()
    async def explain(*args,**kwargs):
        begun.set()
        return await original_run(*args,**kwargs)
    runtime.diagnostics.run=explain
    try:
        await app.start()
        count=int(os.environ.get("REPLACEMENTS","12"))
        for i in range(count):
            plan=await asyncio.wait_for(queue.get(),65)
            await asyncio.wait_for(begun.wait(),10)
            begun.clear()
            assert app.accepted==plan==db.get("accepted") and plan["admission"]["passed"]
            report["activations"].append([elapsed(),plan["id"],plan["status"],resident(os.getpid())])
            assert not app.control_task.done()
            if i==count-1:break
            old=app.explanation
            assert old and runtime.explaining is old
            t=elapsed()
            app.request_plan("synthetic replacement",restart=True)
            await asyncio.wait_for(asyncio.gather(old,return_exceptions=True),15)
            status=db.get("v6.strategic")
            assert old.cancelled() and status["status"]=="incomplete" and status["plan_id"]==plan["id"],status
            assert not runtime.diagnostics.process
            report["cancel"].append(elapsed()-t)
            assert db.get("accepted")==plan
        assert len(set(x[1] for x in report['activations']))==count
        await asyncio.to_thread(check_execution_context,app.snapshot,app.snapshot,app.accepted)
    finally:
        await app.close()
        db.close()
        monitor.cancel()
        await asyncio.gather(monitor,return_exceptions=True)
        gaps=[r-l for l,r in zip(beats,beats[1:])]
        ticks=[a[0] for a in report['ticks']]
        report.update(after=cgroup(),peak_parent=peak_resident_bytes(),max_heartbeat=max(gaps,default=None),
                      max_tick_gap=max([r-l for l,r in zip(ticks,ticks[1:])],default=None),
                      control_period=app.policy.control_period_seconds)
        print(json.dumps(report),flush=True)
    assert len(ticks)>1

if __name__=="__main__":
    if sys.platform=="win32":
        from qualify import restrict,memory_limit
        print("affinity",restrict(),flush=True)
        stats=memory_limit()
        print("before",stats(),flush=True)
    else:
        cpus=sorted(os.sched_getaffinity(0))
        assert len(cpus)>=2 and int(cgroup()["memory.max"])==8*1024**3
        os.sched_setaffinity(0,cpus[:2])
    ctx=mp.get_context("spawn")
    stop,ready=ctx.Event(),ctx.Event()
    bg=ctx.Process(target=contend,args=(stop,ready))
    bg.start()
    try:
        assert ready.wait(30)
        with tempfile.TemporaryDirectory() as tmp:asyncio.run(run(tmp))
    finally:
        stop.set()
        bg.join(10)
        assert bg.exitcode==0
        if sys.platform=="win32":print("after",stats(),flush=True)
