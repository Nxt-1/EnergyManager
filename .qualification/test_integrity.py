"""Cross-stage controls on the frozen qualification tree, fake observations only."""
import sys
from pathlib import Path
sys.path.insert(0,str(Path.cwd()/"tests"))
from dataclasses import replace
from copy import deepcopy
from time import monotonic
import pytest
from test_v6_replay import START, inputs, idle, check, Command, Request
from test_first_slice import tiny, week
from test_plan_recovery import fixture_plan
from energymanager.execution import freeze_execution
from energymanager.publication import admit
from energymanager.v6.capture import capture

@pytest.mark.parametrize("value",[float("inf"),float("-inf"),float("nan"),6.5])
def test_03_18_bad_command_and_nonfinite(value):
    req=Request.capture(**inputs())
    original=idle(req)
    invalid=replace(original,commands=(Command("bad",START,1,value),))
    with pytest.raises(ValueError):check(req,invalid)
    if value!=6.5:
        with pytest.raises(ValueError):check(req,replace(original,dispatch=(replace(original.dispatch[0],import_kw=value),)))

@pytest.mark.parametrize("field",["protocol","phase_switch_seconds"])
def test_02_07_18_foreign_clock(field):
    base=week(tiny())
    s=freeze_execution(base,None,dict(phase=1))
    original=fixture_plan(s,"verified")
    broken=replace(s,execution=deepcopy(s.execution))
    broken.execution[field]-=1
    for operation in (lambda:capture(broken,"unusable",monotonic()),lambda:freeze_execution(broken,None,dict(phase=1)),
                      lambda:admit(broken,original,broken.observation,broken.observation.at)):
        with pytest.raises(ValueError):operation()
    assert not admit(s,original,s.observation,s.observation.at)[1]

def test_02_07_signed_non_delivery():
    base=week(tiny())
    s=freeze_execution(replace(base,observation=replace(base.observation,ev_power_kw=-.035)),None,dict(phase=1))
    plan=fixture_plan(s,"signed")
    result,errors=admit(s,plan,s.observation,s.observation.at)
    assert not errors and result["admission"]["observation"]["ev_power_kw"]==-.035
    assert min(result["flows"]["ev_kw"])==0 and max(result["flows"]["ev_kw"])>0



from test_v6_joint import prices, fixed, evaluate
from test_v6_service import split, short, search, MIN
from energymanager.domain import Goal

def test_03_13_14_full_stock_flat_price_and_direct_delivery():
    # High vehicle inventory and positive, flat purchase/export tariff.
    # No value for terminal stock and no demand. Conversion losses cannot pay.
    args=prices(inputs(ev=55.,house=0.,ess=2.8),purchase=.35,sale=.35)
    args['policy']=replace(args['policy'],ess_value_eur_kwh=0.,ev_value_eur_kwh=0.)
    model=fixed(args)
    checked=evaluate(model,model.req.deadline)
    assert all(not x.import_kw and not x.export_kw for x in checked.candidate.dispatch)
    assert checked.audit.ev==pytest.approx(55.)

def test_06_13_18_early_required_late_solar():
    args=short()
    t=args['start']
    args['goals']=(Goal('early','Required',t+15*MIN,100*10.207/60,'daily'),)
    split(args,{'pv_ac':(0.,2.2)},15)
    result=search(args)
    assert result.best and result.disposition()=='verified'
    rows=result.best.candidate.dispatch
    assert sum(x.import_kw*(x.end-x.start).total_seconds()/3600
               for x in rows if x.end<=t+15*MIN)>=.207/.9-1e-9
    assert any(x.export_kw>0 for x in rows if x.start>=t+15*MIN)

def test_06_10_13_18_best_effort_before_late_pv():
    args = short()
    t = args["start"]
    result = search(split(args, {"pv_ac": (0., 2.2)}, 15))
    assert result.disposition() == "partial" and result.best and not result.certificate
    assert result.best.candidate.commands[0].amps == 8
    assert result.best.audit.goals[-1].stock == pytest.approx(10 + 8*.23*.9*865/3600)
    assert any(d.export_kw > 0 and d.start >= t + 15*MIN for d in result.best.candidate.dispatch)

@pytest.mark.parametrize("later",["pv_ac","pv_dc"])
def test_06_13_18_active_ess_backed_required_work(later):
    a = prices(inputs(START, ev=10., ess=4., house=0., monthly_peak_kw=2.,
                      ev_power_kw=1.38, charger=dict(phase=1,current_a=6,force=2)), .5, .01)
    a["goals"]=(Goal("morning","Early",START+15*MIN,100*10.207/60,"daily"),)
    a["caps"]=replace(a["caps"],maximum_current_a=6,phases=(1,))
    a["policy"]=replace(a["policy"], ev_value_eur_kwh=0.,ess_value_eur_kwh=.1)
    result=search(split(a,{later:(0.,1.5)},15))
    assert result.best and result.disposition()=="verified" and not result.certificate
    rows=result.best.candidate.dispatch
    assert rows[0].ev_kw == pytest.approx(1.38)
    assert all(r.import_kw<1e-9 for r in rows if r.ev_kw)
    assert all(r.ac_out>=r.ev_kw-1e-9 for r in rows if r.ev_kw)
    assert result.best.audit.goals[0].stock>=10.207-1e-9
    assert any(r.charge>0. and r.start>=START+15*MIN for r in rows)
