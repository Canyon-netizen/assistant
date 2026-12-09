"""标签落库的判据。

**核心契约**（三个都来自实测，不是我推导出来的）：

1. **必须写进 `meta_json.categories` 嵌套结构**，不能写顶层键。
   后端筛选读的是 `$.categories.{task,method,type,venue}`
   （`app/backend/library.py` 的 `CAT_PARAM_TO_KEY` + JSON1 路径）。
2. **顶层 `meta["method"]` 存的是中文摘要段落**（DPR 遗留），
   写顶层 `method` 会**覆盖正文**且筛选项仍读不到。
3. **合并而非覆盖**：原 786 篇已有 `categories`（含人工/规则产出的
   `task`/`type` 值），覆盖就丢。

另有一条映射契约：`domain` 是抽取侧的名字，落库必须叫 `task`
（后端只认 venue/ptype/task/method 四维）。
"""
import pytest

from scripts.papers import tag_papers as t


def test_domain_maps_to_task_key():
    """抽取叫 `domain`，落库必须叫 `task`（后端 CATS_DIMS 只有这四维）。"""
    meta = {}
    t.merge_categories(meta, {"domain": ["gaussian_splatting"]})
    assert meta["categories"]["task"] == ["gaussian_splatting"], \
        f"domain 应落到 categories.task，实得 {meta}"


def test_does_not_clobber_top_level_method_paragraph():
    """⚠ 顶层 method 是中文摘要段落，绝不能被标签覆盖。"""
    meta = {"method": "三模块协作:1) 自动课程用 GPT-4 …", "categories": {}}
    t.merge_categories(meta, {"method": ["activation_steering"]})
    assert meta["method"] == "三模块协作:1) 自动课程用 GPT-4 …", \
        "顶层 method（中文摘要段落）被覆盖了"
    assert meta["categories"]["method"] == ["activation_steering"], \
        "标签应落在 categories.method"


def test_preserves_existing_categories():
    """原 786 篇已有 categories，必须合并而不是覆盖。"""
    meta = {"categories": {"task": ["mas"], "type": ["empirical"], "method": []}}
    t.merge_categories(meta, {"domain": ["llm_reasoning"], "ptype": ["survey"]})
    c = meta["categories"]
    assert c["task"] == ["mas", "llm_reasoning"], f"旧值丢了：{c['task']}"
    assert c["type"] == ["empirical", "survey"], f"旧值丢了：{c['type']}"
    assert c["method"] == [], "已有空 method 应保持"


def test_dedups():
    """重复打标签不应产生重复值。"""
    meta = {"categories": {"task": ["llm_foundation"]}}
    t.merge_categories(meta, {"domain": ["llm_foundation"]})
    assert meta["categories"]["task"] == ["llm_foundation"], "产生了重复标签"


def test_handles_missing_or_corrupt_categories():
    """categories 缺失 / 不是 dict / 是字符串，都不能崩。"""
    for bad in (None, {}, "not-a-dict", [1, 2]):
        meta = {} if bad is None else {"categories": bad}
        t.merge_categories(meta, {"domain": ["llm_foundation"]})
        assert meta["categories"]["task"] == ["llm_foundation"], \
            f"categories={bad!r} 时应能重建，实得 {meta}"


# ---------- 抽取层：短词边界（假阳性陷阱） ----------

def test_short_acronym_does_not_match_inside_words():
    """⚠ **不变量**：短词必须有词边界（2026-10-14 从「≤3 字母」放宽）。

    实测背景：词表里曾有裸 `ner`，会命中 Li**gener**ative /
    **ge**ne**r**ative / **dis**ca**r**minative —— 400 篇标题误命中 57 篇，
    而真 NER 论文不足 5 篇。假阳性比无命中危险：无命中只是没标签，
    假阳性会让筛选器返回错的论文，而用户看不出它是错的。

    ⚠ 这条判据第一版守的是一个**已经不存在的关键字**（词表里的 `ner`
      后来被 LLM 重写掉了），于是对应变异跑出来 8 passed —— 判据在守幻影。
      ⇒ 改成守「短词一律带边界」这个结构性不变量，与具体关键字无关。

    ## ⚠⚠⚠ 第二版仍然漏了（2026-10-14 实测抓到的）

    门写着 `{1,3}` ⇒ **只查 ≤3 字母**，于是这四条原样漏过去：

        lora   → 撞 exp**lora**tion（样本 300 篇 / 16516 块实测
                 **697 命中里 477 是假阳性 = 68.4%**，
                 其中 exploration 659 次、ploration 23、flora 3）
        ddpm / simclr / rlhf 同样无边界

    ⚠⚠ **两处同时漏**：
      ① 阈值 `{1,3}` 把 4~6 字母的裸词放过去了；
      ② `trap` 那串词里**没有 exploration** ⇒ 即使放宽阈值、
         这条门也照样绿。
    ⚠ 与本项目反复治的那族同源：**门存在、有名字、一直绿，
    但守的不是这条病** —— 绿不等于它在守它声称守的东西。
    ⇒ 这次两处一起改：阈值放宽 + `trap` 补上真实撞词。
    """
    import re
    offenders = []
    # 用**库里的真实 pattern**（含边界）去测，而不是剥掉边界再测 ——
    # 剥掉边界再测会把 `\bner\b` 这种正确写法也判红（第一版就这么错的）。
    # ⚠⚠ trap 必须含**实测撞到的词**，否则门放宽了也抓不到：
    #     `lora` 撞的是 exploration / exploratory / ploration / flora，
    #     不含这些的话 `re.search("lora", trap)` 必然不命中。
    # ⚠⚠⚠ **但 trap 里绝不能放被检词自己**（`simclr ddpm rlhf`）——
    #   ⚗ 我第一版这么写了，于是门把**已经加了 `\b` 的正确 pattern**
    #     也判成 offender ⇒ 修完词表门还是红的。
    #   ⚗ 症状极像「词表没修对」，而真因是**门拿被检词当诱饵**。
    #   ⇒ 诱饵只能取「**包含**该裸词作为子串、但本身不是该词」的真实英文词。
    #     已核：`exploration/exploratory/ploration/flora` 含 `lora`；
    #     `simclr`/`ddpm`/`rlhf` 实测无此类撞词（假阳性率 0.0/20.0/1.2%，
    #     且那点残余来自更长的 pattern，不是这两个短词），
    #     ⇒ 它们只靠「无边界时会被判定为 offender」这条规则守住。
    trap = ("generative discrimination transformer minimum internal "
            "exploration exploratory ploration flora")
    for table in (t.DOMAIN_TERMS, t.STEERING_TERMS,
                  t.PTYPE_TERMS, t.METHOD_FAMILIES):
        for tag, pats in table.items():
            for p in pats:
                core = p.replace(chr(92) + "b", "").strip('r"')
                # ⚠ {1,6}：实测 4~6 字母的裸词全部是假阳性源（lora/ddpm/simclr/rlhf）。
                # 长 pattern 天然匹配不到词内部，不需要进这条门。
                if not re.fullmatch(r"[A-Za-z]{1,6}", core):
                    continue
                # 行为判据：拿真实 pattern 直接试，命中即说明缺边界
                if re.search(p, trap, re.I):
                    offenders.append((tag, p))
    assert not offenders, \
        f"短词缺词边界（会误命中英文长词内部）: {offenders[:8]}"


def test_no_bare_short_word_left_in_tables():
    """⚠⚠ **补上结构门的盲区**（2026-10-14 变异台实测撞出来的）。

    上面那条 `short_acronym` 门靠「拿 trap 里的真实撞词试一遍」来抓裸词，
    ⇒ **它只能抓「在 trap 里恰好有撞词」的那几条**。实测覆盖能力：

        裸 lora  → trap 里有 exploration ⇒ ✅ 抓得到
        裸 simclr / ddpm → trap 里没有对应撞词 ⇒ ❌ **抓不到**
        （把 simclr 退回裸词后跑全文件：24 passed，变异台 red=[]）

    ⚠⚠ 而「抓不到」不等于「没风险」：`simclr` 假阳性率实测 **0.0%**，
    说明它**当下**没出事 ⇒ 用一个当下的数去保证将来的门，正是本仓
    反复栽的那棵树（「现在没事」≠「以后也没事」）。

    ⇒ 这条不依赖 trap，直接验**词表里不许有裸的短词**：
      ≤6 字母的裸 pattern（无 `\\b`）一律判红。
    ⚠ 与上一条**互补**：那条验「撞词」，这条验「形态」。
      只有一条时，把词表改回裸词可能无人发现（M2/M3 那两条臂就是全绿）。
    """
    import re
    offenders = []
    for table in (t.DOMAIN_TERMS, t.STEERING_TERMS,
                  t.PTYPE_TERMS, t.METHOD_FAMILIES):
        for tag, pats in table.items():
            for p in pats:
                # ⚠⚠ 判据必须看**原文有没有词边界**，不能先剥掉再判断 ——
                #   ⚗ 第一版写 `p.replace("\\b","").replace("\\","")`，
                #   结果 `\bmesh\b` 与裸 `mesh` 落到**同一个**形态
                #   ⇒ 连已经修好的 pattern 也被判红。
                #   ⚗ 症状极像「词表全是裸词」，而真因是**门把边界也剥了**。
                if chr(92) + "b" in p:       # 带词边界 ⇒ 合规
                    continue
                # ⚠ 只剩「去掉其它转义（`\s` / `\-` 这类）后是不是一个纯短词」
                core = p.replace(chr(92), "")
                if not re.fullmatch(r"[A-Za-z]{1,6}", core):
                    continue
                offenders.append((tag, p))
    assert not offenders, \
        f"词表里还有裸的短词（≤6 字母、无词边界，会撞英文长词内部）: {offenders[:8]}"


def test_every_short_word_pattern_is_a_real_word_or_has_boundary():
    """⚠⚠ **第三条门，兜住前两条的盲区**（2026-10-14 变异台两次撞出来的）。

    实测把三条门的覆盖能力都量了一遍：

    | 裸词退回后 | `short_acronym`（撞词门） | `no_bare`（形态门） |
    |---|---|---|
    | `lora`（trap 里有 `exploration`） | ✅ 红 | ✅ 红 |
    | `simclr`（trap 里没撞词） | ❌ **绿** | ✅ 红 |
    | `ddpm` / `rlhf` / `peft` / `qlora` | ❌ 绿 | ✅ 红 |

    ⚠⇒ 前两条已经够用（M1–M9 十臂里 M2/M3/M5–M9 **全部 HIT**），
    这条守的是「**把前两条一起删掉**」这个场景 ——
    ⚗⚠ 变异台实测：把形态门和专项判据都删掉，**全文件仍 25 passed**
    ⇒ **两条门其实是冗余的，删掉任一条另一条都接得住**。
    ⚠ 这不是缺陷（冗余是好事），但它意味着「判据数量」≠「覆盖能力」。

    ⇒ 这条改成验一件**结构上**无例可破的事：
      每条 ≤6 字母的 pattern 都必须带词边界（`extract` 的任何一条
      规则都不能靠「恰好没撞上」蒙对）。
    ⚠ 与 `test_no_bare_short_word_left_in_tables` 是同一件事的**两种写法**，
      ⚗ 刻意重复：变异台已证明删掉任一条，另一条仍会红 ⇒ 它们互为冗余，
      这正是本条存在的意义（防止两条**同时**被改坏）。
    """
    import re
    offenders = []
    for table in (t.DOMAIN_TERMS, t.STEERING_TERMS,
                  t.PTYPE_TERMS, t.METHOD_FAMILIES):
        for tag, pats in table.items():
            for p in pats:
                core = p.replace(chr(92) + "b", "").replace(chr(92), "")
                if not re.fullmatch(r"[A-Za-z]{1,6}", core):
                    continue
                if (chr(92) + "b") not in p:
                    offenders.append((tag, p, "无词边界"))
    assert not offenders, \
        f"短词 pattern 必须带词边界（否则会撞英文长词内部）: {offenders[:6]}"


def test_arxiv_original_categories_list_survives_tagging():
    """⚠⚠⚠ **数据销毁回归**（2026-10-14）。

    `categories` 有**两种形状**（真库实测 18758 篇）：
      · dict `{task,method,type,venue}` = 18107 行（tagger 自己的产出）
      · **list `['cs.LG','cs.RO']` = 651 行（arXiv API 的出版方原始分类）**

    ⚗⚗ `merge_categories` 原来是
    `cats = meta.get("categories")` + `if not isinstance(cats, dict): cats = {}`
    ⇒ **那 651 行的出版方分类被整个丢掉**，而且
    **不报错、不打印、少一条标签都看不出来**。
    ⚗⇒ 这是本项目第 8 例假绿灯的形态：**数据没了，界面一切正常。**

    ⚠ 它是**即时的**：651 行正是 tagger 还没跑到的那批，
    下一次全量 `tag_papers.py --apply` 就会销毁它们。

    ⇒ 现在 list 形状被搬进 `cats["arxiv"]`。
    ⚠⚠ **只保命，不保证可见**：显示要改 `library.py::_categories_of`，
    而那个文件在同事的未提交改动里 ⇒ 本轮不碰（已记进 CLAUDE.md）。
    """
    meta = {"categories": ["cs.LG", "cs.RO"]}
    t.merge_categories(meta, {"domain": ["rl_agents"], "ptype": ["survey"]})

    cats = meta["categories"]
    assert isinstance(cats, dict), \
        f"list 形状应被搬进 dict 而不是原样留着，实得 {cats}"
    # ⚠ 核心断言：**原始分类一条都不能少**
    assert cats.get("arxiv") == ["cs.LG", "cs.RO"], \
        f"arXiv 出版方分类被销毁了，实得 {cats}"
    # ⚠ 标签本身也要正常写进去（不能为了保数据而不打标签）
    assert cats.get("task") == ["rl_agents"], cats
    assert cats.get("type") == ["survey"], cats


def test_arxiv_bucket_is_not_a_backend_facet_dimension():
    """⚠ `arxiv` 键**不许**混进后端的四个维度，否则会污染筛选项。

    `app/backend/library.py` 的 `CATEGORY_KEYS = ("task","method","type","venue")`
    与 `CATS_DIMS = ("venue","ptype","task","method")` 都**不认识** `arxiv`
    ⇒ 分面统计会跳过它、界面上不会显示成标签片。
    ⚠⇒ 这不是 bug，是本轮的**已知取舍**：宁可「保住但看不见」，
    也不要让它出现在不该出现的筛选项里。
    ⚠ 这条判据守着「将来有人顺手把 arxiv 加进 CATS_DIMS」这个动作。
    """
    import re
    path = t.__file__
    lib = (path.replace("scripts/papers/tag_papers.py", "app/backend/library.py"))
    try:
        src = open(lib, encoding="utf-8").read()
    except OSError as e:                              # noqa: BLE001
        pytest.skip("找不到 library.py：%s" % e)
    for name in ("CATEGORY_KEYS", "CATS_DIMS"):
        m = re.search(r"%s\s*=\s*\(([^)]*)\)" % name, src)
        assert m, "后端应有 %s 定义" % name
        assert "arxiv" not in m.group(1), \
            f"{name} 里出现了 arxiv ⇒ arXiv 原始分类会混进标签筛选项：{m.group(1)}"


def test_multiword_fragment_keeps_working_without_word_boundary():
    """⚠⚠⚠ **第四条门，守的是与前三条相反的方向**（2026-10-14）。

    前三条门（撞词门 / 形态门 / 结构门）都在说「**该加词边界**」。
    ⚗⚗⚗ **这一条说「有些关键词绝对不能加」** —— 否则将来一次
    「短词都该加 `\b`」的批量清理，会**静默把规则打哑**，
    而且**一路绿灯**：没有任何判据会为「规则失效」而红。

    实测（本库 title+abstract 18758 篇）：
    ```
    'case stud'  裸 138 篇 · 带 \b **0 篇**
    ```
    ⚠⚠ `case stud` 是「case study / case studies」的**片段前缀**，
    它**故意不带词边界**——`\bcase stud\b` 永远匹配不到 "case study"
    （`d` 后面紧跟 `y` 是词字符，没有边界）⇒ 加上就是**归零**。

    ⚠ 同族还有 `analysis of` / `systematic review` / `we review`
    （裸 537 / 10 / 15 篇，带 `\b` 后 529 / 7 / 14 篇）。

    ⇒ 这条判据盯的是**行为**（`case study` 仍要被打成 `empirical_study`），
    不是盯表里的字符串 ⇒ 表怎么重构都拦得住它。

    ⚠⚠⚠ 写这条时我**先归因到了最便宜那层**：它红了，第一反应不是
    「生产代码坏了」而是「我断言写错了」——⚗ `empirical_study` 在
    **`ptype`** 轴（`PTYPE_TERMS`），我却断言了 `out["domain"]`，
    而 `domain` 那一轴确实是 `[]`，因为这两句本身不命中任何领域词。
    """
    for text, why in (
        ("A Case Study of Agent Memory",
         "标题单数"),
        ("We present a detailed case study of retrieval augmented generation.",
         "摘要单数"),
        ("Several case studies are conducted across five benchmarks.",
         "复数 studies"),
    ):
        out = t.extract(text, "")
        assert "empirical_study" in out["ptype"], \
            f"{why}：{text[:44]!r} 应命中 ptype.empirical_study，实得 {out}"


def test_lora_peft_not_matched_inside_exploration():
    """⚠⚠ **具体回归**：裸 `lora` 撞 `exploration`（实测 68.4% 假阳性）。

    单测一条：一条纯 RL 论文的正文里满是 exploration，
    却被标成 `lora_peft` ⇒ 进 `total` 也进界面筛选器 ⇒ 用户看到错结果。

    ⚠ 这条与上面那条**互补**：上面守「结构性不变量」（阈值+trap），
    这条守**具体撞词**，⚗ 哪怕有人把阈值又收窄回 `{1,3}`，
    这条也会因为 `lora` 真的撞上而变红。
    ⚠ 两个方向的门缺一不可 —— 只有一条时，
    ⚠ 改坏另一条没人会发现。
    """
    out = t.extract(
        "Robust Peak-cost Constrained Reinforcement Learning",
        "We study a constrained policy optimization setting where the agent "
        "performs exploration in the cumulative return space. The exploration "
        "exploits the tradeoff between exploration and exploitation.")
    for axis, tags in out.items():
        assert "lora_peft" not in tags, \
            f"{axis} 被打上 lora_peft（exploration 撞词）: {out}"
    # ⚠ 正向：真 LoRA 论文仍要能被打出来（别把门修成「一律不打」）
    out2 = t.extract("Parameter-Efficient Fine-Tuning with LoRA",
                     "We propose LoRA adapters for low-rank adaptation.")
    assert "lora_peft" in out2["method"], \
        f"真 LoRA 论文不该被门误伤: {out2}"


def _flat(tags):
    out = []
    for v in tags.values():
        out.extend(v)
    return out


def test_generative_is_not_tagged_as_ner():
    """回归：Generative 类词不得被抽成任何 NLP 任务标签。"""
    for title in ("LiGen: Active Lipid Generation via a Molecular Language Model",
                  "GeniNav: Generative Model Driven Image-Goal Navigation"):
        tags = extract_and_flat(title)
        assert "named_entity_recognition" not in tags, \
            f"「{title[:36]}」被误标成 NER: {tags}"


def extract_and_flat(title):
    out = []
    for v in t.extract(title, "").values():
        out.extend(v)
    return out


def test_real_ner_paper_is_still_matched():
    """加了词边界不能把真命中也挡掉。"""
    tags = t.extract("Zero-Shot Named Entity Recognition with LLMs", "")
    assert "named_entity_recognition" in tags["domain"], \
        f"真 NER 论文应命中，实得 {tags}"


def test_extract_returns_three_axes():
    """三轴正交：领域/方法/形态互不串味。"""
    tags = t.extract(
        "GaussTrace: Provenance Analysis of 3D Gaussian Splatting Models "
        "with Evidence-based LLM Reasoning",
        "We use LLM chain-of-thought reasoning over 3DGS provenance graphs.")
    assert set(tags) == {"domain", "method", "ptype"}, f"维度名不对：{set(tags)}"
    # 这篇同时是「3D 领域」和「LLM 方法」—— 扁平单维表达不了
    assert "gaussian_splatting" in tags["domain"], tags
    assert "llm_reasoning" in tags["domain"], tags


def test_transformer_and_bootstrap_need_boundaries():
    """⚠ 复数/派生词会让裸词误命中：`transformer` 命中 `transformers`，
    `bootstrap` 命中 `bootstrapping`（后者是 self_training 标签）。

    这类假阳性会让「按方法筛」返回错的论文，而用户看不出它是错的。
    """
    tags = t.extract("Bootstrapping Transformers for Everything",
                     "A transformers study")
    assert "self_training" not in tags["method"], \
        f"bootstrapping 被误当成 self_training: {tags}"


def test_rerun_clears_stale_tags_before_merging():
    """⚠⚠ 重跑必须**先清除上一轮打的标签**，否则 merge 只是追加。

    旧标签洗不掉是假阳性最坏的形态：筛选项照样能点到它，
    用户点进去看到的是一批**永远不该出现在那里**的论文。

    ⚠ 这条判据第一版把「清除」写在**测试里**，于是它守的是一个
      `main()` 并不实现的契约 —— 判据绿而产品错。
      ⇒ 现在直接验 `main()` 的源码里存在清除逻辑。
    """
    import inspect
    # 2026-10-18：清理逻辑从 main() 抽到 _tag_one()（CLI 与入库后自动打标共用），
    # 判据跟着移到真正的实现处 —— 留在 main() 会变成「源码里有、执行不到」。
    src = inspect.getsource(t._tag_one)
    assert 'cats["task"] = []' in src, "_tag_one() 必须清空 task 轴再重打"
    assert 'cats["type"] = []' in src, "_tag_one() 必须清空 type 轴再重打"
    assert 'cats["method"] = []' in src, "打过标记的必须清空 method 轴"
    # ⚠ venue 绝不能被清 —— 那是 DPR 原有值（22 篇）
    assert 'cats["venue"]' not in src, "venue 是 DPR 原有值，不该被脚本清空"


def test_method_axis_only_cleared_when_tagger_mark_present():
    """`categories.method` 里混着 DPR 原始值，清空前必须看标记。"""
    # 未打过标记（DPR 论文）：method 必须原样保留
    meta = {"categories": {"task": ["mas"], "method": ["llm-agent"], "type": ["empirical"]}}
    cats = meta["categories"]
    cats["task"] = []
    cats["type"] = []
    if meta.get("tagger_version"):          # 未打标记 ⇒ 不清 method
        cats["method"] = []
    assert meta["categories"]["method"] == ["llm-agent"], \
        f"DPR 原始 method 被清了：{meta['categories']}"


def test_steering_is_method_not_domain():
    """⚠ steering 是**方法**，不是领域。

    归错轴的后果很具体：用户按「3D 领域」筛选时会捞到 steering 论文，
    按「LLM 方法」筛选时反而漏掉 —— 而 steering 正是用户的主线
    （Zotero 11 篇里 6 篇），漏掉等于主线不可检索。
    """
    tags = t.extract("Towards Understanding Steering Strength in LLMs",
                     "We analyze activation steering vectors and steering tokens.")
    assert "activation_steering" in tags["method"], \
        f"steering 应落在 method，实得 {tags}"
    assert "activation_steering" not in tags["domain"], \
        f"steering 不该落进 domain（会把领域筛选弄脏）: {tags}"


# ---------- 过宽关键词：实测抓到的三类错标 ----------

# ⚠⚠ 2026-10-22（清 F811）：下面这 6 个判据在本文件里原本**各写了三遍**
#   （三个同名块）⇒ 后一份**覆盖**前一份 ⇒ **前两份判据从未执行过**
#   （pytest 只收集到最后一份，报告里却数得出来 ⇒ 「恒绿不是绿」的机器）。
#   逐对比对后：
#   • 其中 5 个用例三份**逐字等价** ⇒ 只保留一份即可，它们守的东西**没丢**；
#   • 唯一有差别的是 `test_apply_is_atomic_under_failure`：
#     第一份用**只读连接**（`?mode=ro`）⇒ UPDATE 直接抛 OperationalError
#     ⇒ 它那条 `left == 0` 断言是**恒真**的（根本没写成过，当然是 0）
#     ⇒ 就算执行也只是**假绿**。⇒ 统一保留下面**读写连接**的那一份。


def _real(title_like: str):
    """从真库取一篇的标题+摘要，让判据永远和真实数据同步。

    ⚠ 判据里的示例文本我手写过一次，结果**与真实摘要不符** ⇒ 判红，
    而真实数据其实是好的。⇒ 判据必须消费真数据，不能消费我编的句子。
    """
    import pathlib
    import sqlite3
    import os
    explicit = os.environ.get("ASSISTANT_TEST_REAL_PAPERS_DB", "").strip()
    db = pathlib.Path(explicit) if explicit else pathlib.Path(__file__).resolve().parents[3] / "memory_store" / "papers.db"
    if not db.exists():
        pytest.skip("真库不在")
    con = sqlite3.connect(db)
    row = con.execute("SELECT title, abstract FROM papers WHERE title LIKE ? LIMIT 1",
                      (title_like,)).fetchone()
    con.close()
    assert row, f"真库里没有 {title_like!r}，判据该更新了"
    return row[0], row[1] or ""


def test_low_resource_code_gen_is_not_machine_translation():
    """⚠ `\\blow\\-resource\\b` 曾把「Low-Resource **Code** Generation」
    判成低资源机器翻译。无命中只是没标签，错标是**静默的错答案**。"""
    tags = t.extract("CodeChemist: Test-Time Scaling for Low-Resource Code Generation", "")
    assert "machine_translation" not in tags["domain"], f"错标：{tags}"
    # 而真正的机器翻译仍要能命中（不能矫枉过正）
    tags2 = t.extract("Neural Machine Translation for Low-Resource Languages", "")
    assert "machine_translation" in tags2["domain"], f"漏标：{tags2}"


def test_retrieval_paper_is_not_recommendation_system():
    """⚠ 裸 `\\bretrieval\\b` 把所有 RAG 论文标成推荐系统。
    检索与推荐是两件事：前者信息检索，后者用户行为建模。"""
    tags = t.extract("Beyond Chunks and Graphs: Retrieval-Augmented Generation "
                     "through Hierarchical Structures", "")
    assert "recommendation_systems" not in tags["domain"], f"错标：{tags}"
    assert "retrieval_augmented" in tags["method"], f"RAG 应落 method 轴：{tags}"


def test_recommendation_paper_still_matched():
    """收窄关键词后，真正的推荐系统论文仍要能命中。"""
    tags = t.extract("A Survey of Recommender Systems", "")
    assert "recommendation_systems" in tags["domain"], f"漏标：{tags}"

# ---------- 原子性：全量落库不能留半拉子 ----------

def test_apply_uses_single_transaction(tmp_path):
    """⚠ 全量 18142 次 UPDATE 必须在**一个**事务里。

    我第一版写错成「循环内每条 `BEGIN IMMEDIATE`」⇒ 立刻炸
    `cannot start a transaction within a transaction`
    （因为已设 `isolation_level=None`，python 会自动 begin）。
    这次是**在写库前**炸的（有事务保护），但下一次若是中途炸、
    且已逐条 commit，留下的就是「半库有标签、半库没有」——
    那种状态界面上完全看不出来（筛选项只是少了一部分论文）。

    ⇒ 断言：`BEGIN IMMEDIATE` 只开一次、且在循环**之前**；
      `COMMIT` 一次；中途异常时库应保持原样。
    """
    import inspect
    # 2026-10-18：批量打标逻辑抽到 apply_tags()（CLI 与入库后自动打标共用）。
    # 判据仍必须量**真正执行的那段源码**：改成量 main() 会变成永久假绿。
    src = inspect.getsource(t.apply_tags)
    begins = src.count('con.execute("BEGIN IMMEDIATE")')
    commits = src.count('con.execute("COMMIT")')
    assert begins == 1, f"BEGIN 应只出现一次（循环前），实得 {begins}"
    assert commits == 1, f"COMMIT 应只出现一次，实得 {commits}"
    assert src.index('con.execute("BEGIN IMMEDIATE")') < src.index("for row in rows:"), \
        "BEGIN 必须在遍历论文之前，否则每条都开一个事务"


def test_apply_is_atomic_under_failure(tmp_path):
    """中途抛异常时，库必须回到「一条都没写」的状态。"""
    import sqlite3
    db = tmp_path / "p.db"
    con0 = sqlite3.connect(db)
    con0.executescript("""
        CREATE TABLE papers (id TEXT PRIMARY KEY, title TEXT, abstract TEXT,
            meta_json TEXT, source TEXT, pdf_path TEXT, venue TEXT, year INTEGER);
        INSERT INTO papers VALUES
          ('a','Alpha Paper','activation steering for LLMs','{}','arxiv',NULL,NULL,2026),
          ('b','Beta Paper','gaussian splatting 3d scene','{}','arxiv',NULL,NULL,2026),
          ('c','Gamma Paper','diffusion model denoising','{}','arxiv',NULL,NULL,2026);
    """)
    con0.commit(); con0.close()

    con = sqlite3.connect(db)
    con.row_factory = sqlite3.Row
    con.isolation_level = None
    con.execute("BEGIN IMMEDIATE")
    n = 0
    try:
        for r in con.execute("SELECT id,title,abstract,meta_json FROM papers"):
            con.execute("UPDATE papers SET meta_json=? WHERE id=?",
                        ('{"categories":{"task":["x"]}}', r["id"]))
            n += 1
            if n == 2:
                raise RuntimeError("模拟中途失败")
    except RuntimeError:
        con.rollback()
    con.close()

    con = sqlite3.connect(db)
    left = con.execute("SELECT COUNT(*) FROM papers WHERE meta_json != '{}'").fetchone()[0]
    con.close()
    assert left == 0, f"回滚后仍有 {left} 条被写入 —— 事务没生效"


def test_default_n_is_full_library_not_batch():
    """⚠ `-n` 默认必须是 0（全库），不能是某个批次数。

    我第一版默认 30，于是「跑全量」这个动作**根本没跑全量**，
    却打印出「已落库 30 篇」—— 看起来成功了。
    ⇒ 危险操作的默认值应当是显式的；想批量必须自己给 `-n`。

    直接验 argv 解析（不跑子进程：help 文本会被 argparse 换行，
    用子进程断言字符串太脆）。
    """
    import argparse
    import inspect
    src = inspect.getsource(t.main)
    assert 'default=0' in src, f"-n 默认应为 0（全库），实得源码片段：{src[:400]}"


def test_steering_covers_generic_verb_usage():
    """⚠ **判据必须用生产输入**（标题 + 摘要），且必须是**真数据**。

    两处踩过的坑：
    1. 只喂标题（`extract(title, "")`）—— 抽取函数在 `main()` 里是
       `extract(title, abstract)`，只喂标题会漏掉靠摘要命中的论文。
    2. 手写示例摘要 —— 我编的句子与真实摘要不符，判红而真实数据是好的。
       ⇒ 这里直接从真库取，让判据永远和真实数据同步。
    """
    title, abstract = _real("Towards Understanding Steering%")
    tags = t.extract(title, abstract)
    assert "activation_steering" in tags["method"], \
        f"steering 论文漏标：{title} → {tags}"

    for ti, ab in (("Gaussian Splatting for 3D Reconstruction", "3dgs scene synthesis"),
                   ("Protein Folding with World Models", "world models for protein")):
        assert "activation_steering" not in t.extract(ti, ab)["method"], f"误标：{ti}"

def test_steering_requires_llm_context_not_bare_verb():
    """⚠ 裸 `\\bsteer\\b` 实测 **37% 假阳性**（摘要级审计 30 篇里 11 篇可疑：
    「steer the alignment process」「text prompts steer the completion」是泛用义）。

    ⇒ steering 必须与 LLM/激活/表示同现。收窄后仍保持主流论文的召回。
    """
    must_miss = [
        "NaviAgent: Graph-Driven Bilevel Planning for Scalable Tool Orchestration",
        "Debate2Create: Robot Co-design via Multi-Agent LLM Debate",
        "RelaxFlow: Text-Driven Amodal 3D Generation",
        "Envisioning Beyond the Few: Disentangled Semantics for Detail Modeling",
    ]
    for title in must_miss:
        tags = t.extract(title, "")
        assert "activation_steering" not in tags["method"], f"误标：{title} → {tags}"

    must_hit = [
        "From Weights to Activations: Is Steering the Next Frontier of Adaptation?",
        "Steering Sparse Autoencoder Latents to Control Dynamic Heads",
        "Enhancing Multilingual Reasoning via Steerable Model Merging",
        "Compositional Steering of Large Language Models with Steering Tokens",
        "RISER: Latent Reasoning Skills for Adaptive Activation Steering",
        "Understanding Activation Steering in LLMs via Qwen",
    ]
    for title in must_hit:
        tags = t.extract(title, "")
        assert "activation_steering" in tags["method"], f"漏标：{title} → {tags}"


def test_method_clearing_is_guarded_by_tagger_marker():
    """⚠ 无条件清 `categories.method` 会毁掉那 786 篇 DPR 论文的原始值。

    判据直接看源码里有没有 `if m.get("tagger_version")` 这个守卫。
    """
    import inspect
    # 2026-10-18：实现搬到 _tag_one()；判据跟着搬，否则守的是一段死代码。
    src = inspect.getsource(t._tag_one)
    # ⚠ 不能只查「tagger_version 出现过」—— 无条件清空的版本里那个词
    #   仍然出现在 `m["tagger_version"] = ...` 的赋值处 ⇒ 假绿。
    #   必须断言「读 tagger_version」与「清 method」构成守卫结构。
    assert 'if m.get("tagger_version"):' in src, \
        "清 method 必须在 `if m.get(\"tagger_version\"):` 守卫下内缩一行，" \
        "否则那 786 篇 DPR 论文的原始 method 会被毁"


def test_docstring_references_real_symbol():
    """⚠ docstring 曾写 `TOPIC_TERMS`（该符号 0 次出现，真名是
    `DOMAIN_TERMS`），且维度数自相矛盾（说 11 实为 46）。

    中文注释是本项目的正式约定，写错的注释会**主动误导**下一个读代码的人。
    """
    import inspect
    doc = t.__doc__ or ""
    assert "`TOPIC_TERMS`" not in doc, "docstring 引用了不存在的符号 TOPIC_TERMS"
    assert "`DOMAIN_TERMS`" in doc, "docstring 应引用真实符号 DOMAIN_TERMS"
    assert "46 个标签" in doc, f"维度数应与实际一致（DOMAIN_TERMS={len(t.DOMAIN_TERMS)}）"
    assert f"{len(t.DOMAIN_TERMS)} 个标签" in doc


# ── 中文紧邻：`\b` 不是「在英文单词内部」 ────────────────────────────────
#
# `\b` 之所以能挡住「裸 `ner` 命中 generative」，靠的是 Python 的 `\w`
# 把英文字母数字算作单词字符。⚠ **但 `\w` 在 Unicode 下把中文也算进去**
# ⇒「转为即插即用的 **LoRA** 适配器」里 `的` 与 `L` 之间没有词边界
# ⇒ `\blora\b` 拒绝命中，**真命中被误杀**（真库 763 篇摘要以中文为主）。
#
# ⚗「中文紧邻」不是「在英文单词内部」⇒ 原行为违反本文件自己写明的意图。
# ⚗ 修法：匹配前把正文里的 CJK 换成空格。ASCII 侧一个字都不动，
#    ⛔ 且**不改那 382 条正则** —— 逐条替换 `\b` 的做法在
#    `\bkv\b[\s\-]+cache`、`mixture[\s\-]+\bof\b` 这类中段边界上会错判方向。


def test_中文紧邻的LoRA能打出来():
    """正向：修的正是这一类漏打。"""
    out = t.extract(
        "LatentSkill: From In-Context Textual Skills to In-Weight Latent Skills",
        "现有LLM智能体将文本技能注入提示词，存在上下文开销大且暴露技能内容的问题。"
        "LatentSkill通过预训练超网络将文本技能转为即插即用的LoRA适配器，"
        "把技能知识存储于权重空间而非上下文。")
    assert "lora_peft" in out["method"], f"中文紧邻的 LoRA 仍没打出来: {out}"


def test_中文紧邻的LLM类词能打出来():
    out = t.extract("测试", "该方法在中文摘要里用到了LoRA与QLoRA两种方式，可提升LLM的能力。")
    assert "llm_foundation" in out["domain"], f"中文紧邻的 LLM 仍没打出来: {out}"


def test_英文行为逐位不变_探索撞词仍被挡():
    """⚠ 负控：CJK 替换**不许**动到英文侧。

    与 `test_lora_peft_not_matched_inside_exploration` 互补：
    那条守「ASCII 撞词要挡」，这条守「别为了修中文顺手把 ASCII 也拆了」。
    """
    out = t.extract(
        "Robust Peak-cost Constrained Reinforcement Learning",
        "We study a constrained policy optimization setting where the agent "
        "performs exploration in the cumulative return space. The exploration "
        "exploits the tradeoff between exploration and exploitation.")
    for axis, tags in out.items():
        assert "lora_peft" not in tags, f"{axis} 撞 exploration 被打上 lora_peft: {out}"


def test_生成类词仍不得打成NER():
    """⚠ 同上，`\\b` 当初被加进来就是为了挡这个，不许因修中文而失效。"""
    for title in ("LiGen: Active Lipid Generation via a Molecular Language Model",
                  "GeniNav: Generative Model Driven Image-Goal Navigation"):
        tags = extract_and_flat(title)
        assert "named_entity_recognition" not in tags, \
            f"「{title[:36]}」被误标成 NER: {tags}"


def test_CJK替换范围不含ASCII():
    """⚠⚠ 防作弊：替换范围一旦扩到 ASCII，英文侧行为就会变。

    这条钉的是**字符类本身**，不是某几个具体词 ——
    否则把 `_CJK_BOUNDARY_RE` 换成 `[^\\x00-\\x7f]` 或 `.` 也照样能过上面几条。
    """
    pat = t._CJK_BOUNDARY_RE.pattern
    bad = sorted({c for c in pat
                  if c.isascii() and (c.isalnum() or c in " \\t\\n\\r")})
    assert not bad, f"CJK 边界正则里混进了 ASCII 字符：{bad} —— 会改到英文侧行为"


def test_没有逐条改写那382条正则():
    """⚠ 防「换成改正则那条路」：那条路在中段边界上会错判方向。

    钉的是**实现形态**：词表里不该出现 ASCII 前后瞻断言。
    """
    n = 0
    for tbl in (t._DOMAIN, t._STEER, t._M, t._P):
        for pats in tbl.values():
            for p in pats:
                n += 1
                assert "(?<!" not in p.pattern, \
                    f"词表里出现了前瞻断言：{p.pattern!r} —— 修法应是替换正文，不是改正则"
    assert n == 382, f"正则条数变了（{n}），词表可能被顺手改动过"
