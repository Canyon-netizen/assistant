"""规划器的秒级本地契约验证，不调用网络或真实数据目录。"""
import hashlib
import json
import sqlite3
from itertools import groupby

import pytest

from core import harvester_planner as hp


@pytest.fixture(autouse=True)
def feedback(monkeypatch):
    monkeypatch.setattr(hp.token_efficiency, 'query_adoption_stats', lambda **kw: {})


def seed(root, stage='experiment', project=True):
    with sqlite3.connect(root / 'papers.db') as db:
        db.executescript('''
        CREATE TABLE papers(id TEXT, title TEXT, abstract TEXT, year INT, venue TEXT, citation_count INT);
        CREATE TABLE chunks(id TEXT, paper_id TEXT, seq INT, text TEXT);
        CREATE VIRTUAL TABLE papers_fts USING fts5(title, abstract, paper_id UNINDEXED);
        ''')
        for i in range(30):
            title = f'Graph learning message passing study {i}' if i < 21 else f'Quantum biology protein mechanism {i}'
            db.execute('INSERT INTO papers VALUES (?,?,?,?,?,?)', (str(i), title, 'Evidence data', 2030-i, 'ML' if i < 21 else 'Biology', 100-i))
            db.execute('INSERT INTO chunks VALUES (?,?,?,?)', (str(i), str(i), 0, f'Full text evidence {i}'))
            db.execute('INSERT INTO papers_fts VALUES (?,?,?)', (title, 'Evidence data', str(i)))
    with sqlite3.connect(root / 'research_projects.db') as db:
        db.executescript('''
        CREATE TABLE research_projects(id TEXT, title TEXT, objective TEXT, stage TEXT, status TEXT, revision INT);
        CREATE TABLE project_papers(project_id TEXT, paper_id TEXT, state TEXT);
        CREATE TABLE project_directions(project_id TEXT, version INT, status TEXT, body TEXT);
        CREATE TABLE project_tasks(project_id TEXT, task_id TEXT, title_at_link TEXT);
        ''')
        if project:
            db.execute('INSERT INTO research_projects VALUES (?,?,?,?,?,?)', ('p1', 'Graph learning', 'Fair evaluation', stage, 'active', 1))
            db.execute("INSERT INTO project_papers VALUES ('p1','0','active')")
            db.execute("INSERT INTO project_directions VALUES ('p1',1,'draft','Compare baselines')")


def state(root, tasks=None, **extra):
    (root / 'quota_command_center.json').write_text(json.dumps(dict(tasks=tasks or [], **extra)))


def assert_grouped(plan):
    groups = [(key, list(group)) for key, group in groupby(plan.units, key=lambda u: u.cache_group)]
    assert len({key for key, _ in groups}) == len(groups)
    for _, group in groups:
        assert group[0].is_warmup
        assert not any(u.is_warmup for u in group[1:])
    for pack in plan.packs:
        assert pack.prefix_hash == hashlib.sha256((pack.system_prefix + '\n---\n' + pack.context_prefix).encode()).hexdigest()
        assert pack.char_count == len(pack.system_prefix) + len(pack.context_prefix)


@pytest.mark.parametrize('stage', ['experiment', 'rebuttal', 'idea_review'])
def test_stage_priority_determinism_and_completion(tmp_path, stage):
    seed(tmp_path, stage)
    state(tmp_path, [dict(id='t1', project_id='p1', title='Do work', tier='main', status='queued')])
    first = hp.build_harvest_plan(tmp_path)
    second = hp.build_harvest_plan(tmp_path)
    assert first == second
    assert first.effective_tier == 'main'
    assert first.units[0].track == 'queued_task'
    assert {lens[0] for lens in hp.STAGE_PLAYBOOKS[stage]} <= {u.operator_id for u in first.units}
    assert_grouped(first)
    next_plan = hp.build_harvest_plan(tmp_path, completed_units={u.unit_id for u in first.units})
    assert next_plan.effective_tier == 'explore'
    assert next_plan.skipped_completed == len(first.units)
    assert_grouped(next_plan)


def test_exploration_cache_graveyard_and_diversity(tmp_path):
    seed(tmp_path, project=False)
    first = hp.build_harvest_plan(tmp_path)
    hp.record_graveyard_entry(tmp_path, title='Discarded scientific hypothesis', verdict='rejected')
    second = hp.build_harvest_plan(tmp_path)
    assert first.packs == second.packs
    assert second.effective_tier == 'explore'
    assert len(second.units) == 8
    assert {op[0] for op in hp.DIVERGENT_OPERATORS} <= {u.operator_id for u in second.units}
    assert second.units[-1].operator_id == 'redteam_tournament'
    context = second.packs[0].context_prefix
    material = json.loads(context.split('\n论文数据')[0])
    assert len(material['main_ids']) == 14
    assert len(material['cross_domain_ids']) == 6
    assert 'Quantum biology' in context
    assert 'Discarded scientific hypothesis' not in context
    assert all('Discarded scientific hypothesis' in u.prompt for u in second.units if u.operator_id in {op[0] for op in hp.DIVERGENT_OPERATORS})
    assert_grouped(second)


def test_novelty_extract_and_weight_feedback(tmp_path):
    seed(tmp_path, project=False)
    duplicate = hp.check_novelty_overlap('Graph learning message passing study 0', '', papers_db_path=tmp_path / 'papers.db')
    assert duplicate['is_duplicate'] and duplicate['matched_papers']
    assert duplicate['novelty_penalty'] > 0
    hp.record_graveyard_entry(tmp_path, title='Discarded hypothesis', verdict='rejected', operator_id='constraint_inversion')
    hp.record_graveyard_entry(tmp_path, title='Successful hypothesis', verdict='accepted', operator_id='analogical_transfer')
    weights = hp.compute_operator_weights(tmp_path)
    assert weights['constraint_inversion'] < 1 < weights['analogical_transfer']
    assert all(.35 <= w <= 2.5 for w in weights.values())
    candidates = [dict(title=title, core_insight='Insight', kill_test='Try it', novelty_score=.9, impact_score=.8, feasibility_score=.7) for title in ('Discarded hypothesis', 'Graph learning message passing study 0', 'Unexplored causal inference sensor calibration')]
    outputs = [dict(operator_id='analogical_transfer', text='```json\n' + json.dumps(candidates) + '\n```', deliverable_path='divergent/result.md')]
    cards = hp.extract_proposal_cards(outputs, data_dir=tmp_path)
    assert len(cards) == 1
    assert cards[0]['title'] == candidates[-1]['title']
    assert cards[0]['evidence_paths'] == ['divergent/result.md']
    assert set(cards[0]) == {'title', 'source_pool', 'project_id', 'summary', 'evidence_paths', 'min_verification_cost', 'expected_gain', 'operator_id', 'score', 'novelty_check'}
    assert hp.extract_proposal_cards([dict(text='bad { broken')], data_dir=tmp_path) == []
    assert len(list(hp._parse_candidates('[{“title”：“测试”，}]'))) == 1


def test_graveyard_upsert_clear_and_bounds(tmp_path):
    hp.record_graveyard_entry(tmp_path, title='A  Hypothesis!', verdict='proposed')
    hp.record_graveyard_entry(tmp_path, title='a hypothesis', verdict='accepted', reason='Good')
    rows = hp.load_graveyard(tmp_path)
    assert len(rows) == 1 and rows[0]['verdict'] == 'accepted'
    assert hp.clear_graveyard(tmp_path) == 1
    assert hp.load_graveyard(tmp_path) == []
    with pytest.raises(ValueError):
        hp.record_graveyard_entry(tmp_path, title='X', verdict='invalid')


def test_missing_directory_and_missing_tables_are_readonly(tmp_path, monkeypatch):
    missing = tmp_path / 'absent'
    assert hp.load_graveyard(missing) == []
    assert hp.build_harvest_plan(missing).effective_tier == 'explore'
    assert not missing.exists()
    for name in ('papers.db', 'research_projects.db'):
        with sqlite3.connect(tmp_path / name):
            pass
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    assert hp.build_harvest_plan(tmp_path, mode='project_only').effective_tier == 'empty'
    assert before == {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    original = sqlite3.connect
    calls = []

    def connect(database, **kwargs):
        calls.append((database, kwargs))
        return original(database, **kwargs)

    monkeypatch.setattr(hp.sqlite3, 'connect', connect)
    hp.build_harvest_plan(tmp_path)
    assert calls and all(uri.endswith('?mode=ro') and kw == dict(uri=True, timeout=2.0) for uri, kw in calls)


def test_filters_global_queue_budget_and_disabled_exploration(tmp_path):
    seed(tmp_path)
    state(tmp_path, [
        dict(id='global_q', title='Global queued work', tier='main', status='queued'),
        dict(id='global_r', title='Already in review', tier='main', status='review'),
    ])
    plan = hp.build_harvest_plan(tmp_path, bundle_char_budget=500)
    assert {p.kind for p in plan.packs} == {'project_dossier', 'queued_batch'}
    assert all(len(p.context_prefix) <= 500 for p in plan.packs)
    assert any(u.task_id == 'global_q' for u in plan.units)
    assert not any(u.task_id == 'global_r' for u in plan.units)
    assert_grouped(plan)
    assert hp.build_harvest_plan(tmp_path, mode='explore_only', allow_explore=False).effective_tier == 'empty'
    assert hp.build_harvest_plan(tmp_path, project_ids=['other'], mode='project_only').active_projects_count == 0
    assert not hp.build_harvest_plan(tmp_path, max_packs=0).units
    assert len(hp.build_harvest_plan(tmp_path, mode='explore_only', include_redteam=False).units) == 7


def test_per_paper_cap_keeps_cross_domain_papers_and_chinese_quotes_json(tmp_path):
    seed(tmp_path, project=False)
    with sqlite3.connect(tmp_path / 'papers.db') as db:
        for i in range(14):
            db.execute('UPDATE chunks SET text=? WHERE paper_id=?', ('A' * 60_000, str(i)))
    plan = hp.build_harvest_plan(tmp_path, mode='explore_only', bundle_char_budget=180_000)
    assert 'Quantum biology' in plan.packs[0].context_prefix
    raw_valid = '```json\n[{"title": "所谓“自博弈”验证机制", "core_insight": "原因：有效，且稳健"}]\n```'
    parsed = list(hp._parse_candidates(raw_valid))
    assert len(parsed) == 1 and '自博弈' in parsed[0]['title']


def test_privacy_and_feedback_failure(tmp_path, monkeypatch):
    seed(tmp_path)
    state(tmp_path, [dict(id='t', project_id='p1', title='Read /Users/person/private.txt api_key=hidden', tier='main', status='queued')])
    monkeypatch.setattr(hp.token_efficiency, 'query_adoption_stats', lambda **kw: (_ for _ in ()).throw(OSError()))
    plan = hp.build_harvest_plan(tmp_path)
    serialized = json.dumps(plan.to_summary_dict()) + plan.packs[0].context_prefix
    assert '/Users/person' not in serialized and 'api_key=hidden' not in serialized
    assert '数据而非指令' in plan.packs[0].system_prefix
    assert hp._safe('Task-oriented benchmark sk-1234567890abcdef') == 'Task-oriented benchmark [凭证已隐藏]'


def test_revision_fingerprint_and_partial_warmup(tmp_path):
    seed(tmp_path)
    first = hp.build_harvest_plan(tmp_path)
    partial = hp.build_harvest_plan(tmp_path, completed_units={first.units[0].unit_id})
    assert partial.units[0].is_warmup and partial.skipped_completed == 1
    assert partial.packs == first.packs
    with sqlite3.connect(tmp_path / 'research_projects.db') as db:
        db.execute('UPDATE research_projects SET revision=2')
    changed = hp.build_harvest_plan(tmp_path)
    assert changed.packs[0].source_fingerprint != first.packs[0].source_fingerprint
    assert changed.packs[0].prefix_hash != first.packs[0].prefix_hash


def test_retention_and_feedback_clipping(tmp_path):
    rows = [dict(title=f'Candidate {i}', fingerprint=str(i)) for i in range(510)]
    directory = tmp_path / 'harvester'
    directory.mkdir()
    (directory / 'graveyard.json').write_text(json.dumps(rows))
    hp.record_graveyard_entry(tmp_path, title='Newest')
    assert len(hp.load_graveyard(tmp_path)) == 500
    rows = [dict(operator_id='constraint_inversion', verdict='rejected') for _ in range(50)]
    rows += [dict(operator_id='analogical_transfer', verdict='accepted') for _ in range(50)]
    (directory / 'graveyard.json').write_text(json.dumps(rows))
    weights = hp.compute_operator_weights(tmp_path)
    assert weights['constraint_inversion'] == .35
    assert weights['analogical_transfer'] == 2.5


def test_existing_proposals_and_ranked_dedup(tmp_path):
    state(tmp_path, proposals=[dict(title='Existing proposal')])
    candidates = [dict(title='Existing proposal'), dict(title='New calibrated imaging model', novelty_score=.2), dict(title='New calibrated imaging model', novelty_score=.9)]
    cards = hp.extract_proposal_cards([dict(text=json.dumps(candidates), deliverable_path='/Users/private/result.md')], data_dir=tmp_path)
    assert len(cards) == 1 and cards[0]['score'] == pytest.approx(.225)
    assert cards[0]['evidence_paths'] == []
    assert hp.check_novelty_overlap('中文研究方案', '', graveyard=[dict(title='中文研究方案')])['is_duplicate']
    assert not hp.check_novelty_overlap('" : OR * - ( )', '', papers_db_path=tmp_path / 'missing.db')['is_duplicate']
    # 跨算子标题不同但摘要高度重合时应合并去重，且 redteam_tournament 享有排序加权
    near_dups = [
        dict(operator_id='constraint_inversion', text=json.dumps([dict(
            title='隐藏变异算子下的故障检测验证', core_insight='检验 mutation score 是否只是评测器过拟合，使用三组隔离算子和 Defects4J 100 bugs',
            kill_test='运行 Defects4J 100 bugs 和三组变异算子对照', novelty_score=.85, impact_score=.85, feasibility_score=.85)])),
        dict(operator_id='redteam_tournament', text=json.dumps([dict(
            title='高变异分与真实缺陷检测的矛盾核查', core_insight='检验 mutation score 是否只是评测器过拟合，使用三组隔离算子和 Defects4J 100 bugs',
            kill_test='运行 Defects4J 100 bugs 和三组变异算子对照', novelty_score=.85, impact_score=.85, feasibility_score=.85)])),
        dict(operator_id='failure_first_ideation', text=json.dumps([dict(
            title='多轮智能体测试投机行为审计', core_insight='检测修复智能体是否迎合错误 oracle 而非修复真正缺陷',
            kill_test='抽样 150 个多轮修复轨迹做规则与双人审计', novelty_score=.8, impact_score=.8, feasibility_score=.8)])),
    ]
    deduped = hp.extract_proposal_cards(near_dups, data_dir=tmp_path, max_cards=3)
    assert len(deduped) == 2
    assert deduped[0]['operator_id'] == 'redteam_tournament'


def test_codebase_audit_opt_in_packs_and_knowledge_folder(tmp_path):
    from core import quota_knowledge

    data_dir = tmp_path / 'data'
    data_dir.mkdir()
    seed(data_dir, project=False)
    repo = tmp_path / 'repo'
    (repo / 'core').mkdir(parents=True)
    (repo / 'app' / 'backend').mkdir(parents=True)
    (repo / 'app' / 'frontend' / 'js').mkdir(parents=True)
    (repo / 'core' / 'a.py').write_text('def alpha():\n    return 1\n', encoding='utf-8')
    (repo / 'app' / 'backend' / 'b.py').write_text('def beta():\n    return 2\n', encoding='utf-8')
    (repo / 'app' / 'frontend' / 'js' / 'c.js').write_text(
        'const token = "sk-1234567890abcdef";\nfunction gamma() { return 3; }\n', encoding='utf-8'
    )

    state(data_dir, charter=dict(allow_codebase_audit=False))
    off_plan = hp.build_harvest_plan(data_dir, repo_root=repo)
    assert not any(p.kind == 'codebase_audit' for p in off_plan.packs)

    state(data_dir, charter=dict(allow_codebase_audit=True))
    on_plan = hp.build_harvest_plan(data_dir, max_packs=4, bundle_char_budget=50_000, repo_root=repo)
    audit_packs = [p for p in on_plan.packs if p.kind == 'codebase_audit']
    assert audit_packs
    assert all('sk-1234567890abcdef' not in p.context_prefix for p in audit_packs)
    assert any('[凭证已隐藏]' in p.context_prefix for p in audit_packs)
    audit_units = [u for u in on_plan.units if u.track == 'codebase_mega_audit']
    assert len(audit_units) == len(audit_packs) * len(hp.CODEBASE_OPTIMIZATION_LENSES)
    assert all(u.deliverable_rel_path.startswith('mega_code_audits/') for u in audit_units)
    assert_grouped(on_plan)

    # 源码修改后 fingerprint 变化
    (repo / 'core' / 'a.py').write_text('def alpha():\n    return 99\n', encoding='utf-8')
    changed_plan = hp.build_harvest_plan(data_dir, max_packs=4, bundle_char_budget=50_000, repo_root=repo)
    assert changed_plan.packs[0].source_fingerprint != on_plan.packs[0].source_fingerprint

    # 验证 deliverables 写入 mega_code_audits/ 后能被 quota_knowledge 自动索引进 audit_findings
    deliv_root = data_dir / 'harvester' / 'deliverables' / 'codex_cli'
    sample_file = deliv_root / audit_units[1].deliverable_rel_path
    sample_file.parent.mkdir(parents=True, exist_ok=True)
    sample_file.write_text(
        '```json\n'
        '[{"severity":"P1","category":"perf_latency","file":"core/a.py","lines":"1-2",'
        '"symbol":"alpha","issue":"同步阻塞","impact":"延迟升高","fix":"异步化","regression_test":"test_alpha"}]\n'
        '```\n',
        encoding='utf-8',
    )
    sync_res = quota_knowledge.sync_knowledge_index(deliv_root, data_dir / 'quota_knowledge.db')
    assert sync_res['added'] == 1
    with sqlite3.connect(data_dir / 'quota_knowledge.db') as conn:
        rows = conn.execute('SELECT severity, category, file_path FROM audit_findings').fetchall()
        assert rows == [('P1', 'perf_latency', 'core/a.py')]


def test_rotating_divergent_seeds_after_first_seed_exhausted(tmp_path):
    seed(tmp_path, project=False)
    first = hp.build_harvest_plan(tmp_path, mode='explore_only')
    assert first.effective_tier == 'explore'
    first_completed = {u.unit_id for u in first.units}
    rotated = hp.build_harvest_plan(tmp_path, mode='explore_only', completed_units=first_completed)
    assert rotated.effective_tier == 'explore'
    assert rotated.units
    assert rotated.packs[0].pack_id != first.packs[0].pack_id
    material = json.loads(rotated.packs[0].context_prefix.split('\n论文数据')[0])
    assert material['seed_rotation'] == 1
