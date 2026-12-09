"""网络等待不锁住编辑；完成后合并当前 seen，不能回写旧配置。"""
import threading
from concurrent.futures import ThreadPoolExecutor
import pytest
from skills.research import arxiv_daily as ad
from app.backend.paper_subscriptions import SubscriptionStore


@pytest.fixture
def store(tmp_path,monkeypatch):
    monkeypatch.setenv('ASSISTANT_DATA_DIR',str(tmp_path))
    monkeypatch.setenv('ARXIV_DAILY_CONFIG',str(tmp_path/'arxiv_daily.json'))
    s=SubscriptionStore(); s.save('research',{'keywords':'first','revision':s.read()['revision']},create=True)
    return s,tmp_path


@pytest.mark.parametrize('change',['edit','pause','remove'])
def test_edit_during_real_digest_does_not_get_overwritten(store,change):
    s,path=store; entered=threading.Event(); release=threading.Event()
    def runner(**kwargs):
        entered.set(); assert release.wait(3)
        return [{'arxiv_id':'test-paper','title':'Measured paper','summary':'real fixture',
                 'arxiv_url':'https://arxiv.org/abs/test-paper','authors':[]}]
    with ThreadPoolExecutor(2) as pool:
        digest=pool.submit(ad.run_digest,'research',out=str(path/'digest.md'),arxiv_runner=runner)
        assert entered.wait(2)
        def update():
            if change=='remove': return ad.run(action='remove',name='research')
            value=s.read(); options={**value['subscriptions'][0],'revision':value['revision']}
            options.update({'keywords':'second'} if change=='edit' else {'enabled':False})
            return s.save('research',options)
        try:
            saved=pool.submit(update).result(1)  # 在网络闸门打开之前完成编辑。
        finally: release.set()
        result=digest.result(2)
    current=ad._load(ad._config_path())
    assert result['new_count']==1 and result['seen_update']=='subscription_changed'
    assert not current['seen'].get('research')
    if change=='remove': assert 'research' not in current['subscriptions']
    if change=='edit': assert current['subscriptions']['research']['keywords']=='second'
    if change=='pause': assert current['subscriptions']['research']['enabled'] is False


def test_digest_merges_other_subscription_and_seen_changes(store):
    s,path=store
    def runner(**kwargs):
        ad.run(action='add',name='other',keywords='unrelated')
        data=ad._load(ad._config_path()); data['seen']['other']=['kept']; ad._save(ad._config_path(),data)
        return [{'arxiv_id':'test-paper','title':'Measured paper','arxiv_url':'https://arxiv.org/abs/test-paper'}]
    r=ad.run_digest('research',out=str(path/'digest.md'),arxiv_runner=runner)
    data=ad._load(ad._config_path())
    assert r['seen_update']=='saved' and data['seen']['research']==['test-paper']
    assert data['seen']['other']==['kept'] and 'other' in data['subscriptions']


def test_skill_add_preserves_paused_state_and_seen(store):
    s,_=store; before=s.read(); options={**before['subscriptions'][0],'enabled':False,'revision':before['revision']}
    s.save('research',options)
    data=ad._load(ad._config_path()); data['seen']['research']=['kept']; ad._save(ad._config_path(),data)
    ad.run(action='add',name='research',keywords='new direction')
    data=ad._load(ad._config_path())
    assert data['subscriptions']['research']['enabled'] is False and data['seen']['research']==['kept']
