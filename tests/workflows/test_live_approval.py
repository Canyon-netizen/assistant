"""真实控制器边界：时限、并发、快照隔离和失败不放行。"""
import threading
import time
from concurrent.futures import ThreadPoolExecutor
import pytest
from workflows.control import RunControl, ApprovalConflict
from workflows import ValueRecorder, run_workflow
from workflows.engine import validate_workflow_definition

def control(rid='boundary'):
    c=RunControl(rid,interactive_human=True); assert c.begin_step('review'); return c

def test_deadline_is_checked_when_deciding_even_if_waiter_has_not_resumed():
    c=control()
    def ready(meta):
        c._approval_deadline=time.monotonic()-1
        with pytest.raises(ApprovalConflict,match='过期'):
            c.decide('review',meta['request_id'],True)
    result=c.wait_for_approval('review',ValueRecorder().snapshot({'value':25}),1,ready)
    assert result['state']=='expired'

def test_two_concurrent_decisions_only_one_is_received():
    c=control(); entered=threading.Event(); decisions=[]
    with ThreadPoolExecutor(3) as pool:
        waiter=pool.submit(c.wait_for_approval,'review',ValueRecorder().snapshot({'value':25}),5,lambda m:entered.set())
        try:
            assert entered.wait(2); token=c.snapshot()['approval']['request_id']
            barrier=threading.Barrier(2)
            def decide(value):
                barrier.wait(2)
                try: return c.decide('review',token,value)['state']
                except ApprovalConflict: return 'conflict'
            decisions=[f.result(2) for f in [pool.submit(decide,True),pool.submit(decide,False)]]
            result=waiter.result(2)
        finally: c.request_stop()
    assert decisions.count('conflict')==1
    assert result['state'] in ('approved','rejected') and result['state'] in decisions

def test_input_preview_snapshot_cannot_be_modified_to_allow_unreadable_request():
    c=control()
    def ready(meta):
        snap=c.snapshot(); snap['approval']['preview']={'state':'recorded','value':{'fake':'text'}}
        with pytest.raises(ApprovalConflict,match='不可用'):
            c.decide('review',meta['request_id'],True)
        c.decide('review',meta['request_id'],False)
    assert c.wait_for_approval('review',{'state':'unavailable','reason':'不可读'},5,ready)['state']=='rejected'

def test_callback_failure_seals_request_and_releases_capacity():
    c=control()
    def broken(_): raise OSError('模拟状态发布失败')
    with pytest.raises(OSError): c.wait_for_approval('review',ValueRecorder().snapshot({}),5,broken)
    assert c.snapshot()['approval'] is None
    def reject(meta): c.decide('review',meta['request_id'],False)
    assert c.wait_for_approval('review',ValueRecorder().snapshot({}),5,reject)['state']=='rejected'

def test_capacity_is_bounded_and_slots_are_returned_on_stop():
    controls=[control('limit-'+str(i)) for i in range(9)]; events=[threading.Event() for _ in range(8)]
    with ThreadPoolExecutor(8) as pool:
        futures=[]
        try:
            for c,event in zip(controls,events):
                futures.append(pool.submit(c.wait_for_approval,'review',ValueRecorder().snapshot({}),5,lambda m,e=event:e.set()))
            assert all(e.wait(2) for e in events)
            denied=controls[8].wait_for_approval('review',ValueRecorder().snapshot({}),5,lambda m:pytest.fail('超限不得发布'))
            assert denied['state']=='unavailable' and '8' in denied['reason']
        finally:
            for c in controls: c.request_stop()
        assert all(f.result(2)['state']=='stopped' for f in futures)
    c=control('returned')
    assert c.wait_for_approval('review',ValueRecorder().snapshot({}),5,lambda m:c.decide('review',m['request_id'],True))['state']=='approved'

@pytest.mark.parametrize('timeout',[0,86401,True,1.5,'60',None])
def test_invalid_timeout_is_rejected_before_running_steps(timeout):
    with pytest.raises(ValueError,match='整数秒'):
        validate_workflow_definition({'steps':[{'id':'review','type':'human','approval_timeout_seconds':timeout}]})

def test_timeout_on_nonhuman_node_is_not_silently_ignored():
    with pytest.raises(ValueError,match='human'):
        validate_workflow_definition({'steps':[{'id':'x','skill':'unit_convert','approval_timeout_seconds':60}]})

def test_unresolved_review_input_fails_even_with_skip_without_calling_callback(tmp_path,monkeypatch):
    monkeypatch.setenv('ASSISTANT_DATA_DIR',str(tmp_path)); p=tmp_path/'unresolved.yaml'
    p.write_text('name: unresolved\nsteps:\n  - id: review\n    type: human\n    prompt: "${missing}"\n    on_error: skip\n  - id: after\n    prompt: 不应执行\n')
    c=RunControl('unresolved',interactive_human=True)
    r=run_workflow(str(p),run_id='unresolved',run_control=c,on_human_step=lambda *a:pytest.fail('不能调用默认回调'))
    assert r.status=='failed' and r.steps[1].status=='skipped'
    assert r.steps[0].human_decision['state']=='unavailable'

def test_nonboolean_direct_decision_is_not_treated_as_true():
    c=control()
    def ready(meta):
        with pytest.raises(ApprovalConflict,match='布尔'):
            c.decide('review',meta['request_id'],'false')
        c.decide('review',meta['request_id'],False)
    assert c.wait_for_approval('review',ValueRecorder().snapshot({}),5,ready)['state']=='rejected'

@pytest.mark.parametrize('shutdown',[False,True])
def test_stop_before_wait_does_not_create_or_publish_request(shutdown):
    c=control()
    c.interrupt_for_shutdown() if shutdown else c.request_stop()
    assert c.wait_for_approval('review',ValueRecorder().snapshot({}),5,lambda m:pytest.fail('停止后不能再等待'))=={'state':'interrupted' if shutdown else 'stopped'}
