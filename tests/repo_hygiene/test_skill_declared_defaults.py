"""YAML 声明的 `default` 必须与 Python 签名的默认值一致。

## 起因（2026-10-02，skills/paper_review）

    skills/research/paper_review.yaml:30    action: default: generate
    skills/research/paper_review.py:282     def run(action: str = "schema", …)

    def run(action="schema", text=…)  →  {"error": "schema 动作需要 review_json 参数"}

读 schema 的人（LLM 按 schema 填参数、模板作者照着写）看到 `default: generate`，
会理所当然地省略 `action` 并给 `text`，期待拿到一份生成好的 review ——
实际拿到的是一句错误。**没有异常、只有返回值里的 error。**

（`app/backend/chat.py:487` 已经会检出内层 error 并报 `ok: False`，
所以用户至少看得见错误、不是静默 —— 但「契约说 A、代码做 B」本身仍是缺陷：
它决定了谁在什么时候拿到那句错误。）

## 为什么修 YAML 而不是改代码

`schema` 是**安全的一侧**：纯本地校验，不依赖 LLM。
改成 `generate` 等于「默认去调一个可能根本没装的模型」，
出错方向从「参数不匹配」变成「没有 LLM」——更糟。
所以真实默认值是对的，错的是声明。

## 这条测试是**通用**的，不是给 paper_review 写的一次性用例

全仓 `skills/*.yaml` 逐个比：YAML `inputs.properties.<名>.default`
vs `skills/<module>.py` 里 `run()` 相应参数的默认值。
只判**不一致**，不判「YAML 没写 default 但 Python 有」——
后者是合法写法（调用方自己给值），不是缺陷。

⚠ 只在**两边都声明**时比较。Python 侧用 AST 读默认值字面量，
读不到的（`None` 之外的表达式、`**kwargs`）一律**跳过而不是判失败** ——
把「看不出来」当成「不一致」会产出一堆假红，而假红多了就没人看这条测试了。
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

import pytest
import yaml

from tests.skill_discovery import SKILL_DOMAINS, get_skill_file_path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

SKILLS = ROOT / "skills"


def _yaml_defaults() -> dict:
    """{skill_name: {参数名: 声明的默认值}}"""
    out = {}
    yaml_files = list(sorted(SKILLS.glob("*.yaml")))
    for dom in SKILL_DOMAINS:
        dom_dir = SKILLS / dom
        if dom_dir.is_dir():
            yaml_files.extend(sorted(dom_dir.glob("*.yaml")))
    for y in yaml_files:
        if y.name == "registry.yaml":
            continue
        try:
            doc = yaml.safe_load(y.read_text(encoding="utf-8")) or {}
        except yaml.YAMLError:
            continue
        name = doc.get("name") or y.stem
        # ⚠ 键名是 `input_schema`，不是 `inputs`。
        #   实测 `grep -l '^inputs:' skills/*.yaml` → 0 个，
        #   `grep -l 'input_schema:'` → 89 个。我第一版写成 `inputs`，
        #   于是比到 0 个参数，而断言写的是 `checked >= 5` ——
        #   靠那条「比价逻辑多半没跑起来」的自检才发现，而不是靠它变红。
        props = ((doc.get("input_schema") or {}).get("properties") or {})
        defaults = {}
        for pname, spec in props.items():
            if isinstance(spec, dict) and "default" in spec:
                defaults[pname] = spec["default"]
        if defaults:
            out[name] = defaults
    return out


def _py_defaults(module_name: str) -> dict:
    """{参数名: 默认值的字面量}，只取能静态读出来的。"""
    py = get_skill_file_path(module_name, ".py")
    if py is None or not py.is_file():
        return {}
    try:
        tree = ast.parse(py.read_text(encoding="utf-8"))
    except SyntaxError:
        return {}
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if node.name != "run":
            continue
        out = {}
        args = node.args
        # ⚠ 默认值只对应**尾部**参数，必须按偏移量对齐。
        #   `zip(args, defaults)` 从左往右配是错的 —— `def run(a, b=1, c=2)`
        #   会配成 a↔1、b↔2，于是 b 的默认值被读成 2、c 干脆丢掉。
        #   第一版就这么写的，症状是报出一堆风马牛不相及的
        #   「citation_network.direction: YAML='references' Python=50」。
        off = len(args.args) - len(args.defaults)
        pairs = list(zip(args.args[off:], args.defaults))
        for arg, d in pairs:
            if arg.arg in ("self", "cls"):
                continue
            try:
                out[arg.arg] = ast.literal_eval(d)
            except (ValueError, SyntaxError, TypeError):
                continue          # 读不出来的跳过，不判失败
        return out
    return {}


def _module_of(doc_name: str) -> str:
    y = get_skill_file_path(doc_name, ".yaml")
    if y is not None and y.is_file():
        try:
            doc = yaml.safe_load(y.read_text(encoding="utf-8")) or {}
            return str(doc.get("module") or doc.get("name") or doc_name)
        except yaml.YAMLError:
            return doc_name
    return doc_name


def _non_scalar_mismatches():
    out = []
    for name, ydefs in sorted(_yaml_defaults().items()):
        pydefs = _py_defaults(_module_of(name))
        for pname, yval in sorted(ydefs.items()):
            if pname in pydefs and pydefs[pname] != yval:
                out.append((name, pname))
    return out


class TestDeclaredDefaultsMatchCode:
    # 只对**标量**默认值判失败。列表/字典的「不一致」分两类，
    # 而这两类都不是本测试能替人决定的：
    #   · 形状不同、值相同 —— `ode_solve.t_span` YAML `[0, 10]`
    #     vs Python `(0.0, 10.0)`，语义一样（YAML 只能写列表）
    #   · Python 侧是 None —— `pdf_parser.extract` YAML `["text"]`
    #     vs Python `None`，到底是「YAML 骗人」还是「代码内部另有默认」
    #     要看函数体，属于逐个判断的活
    # 把它们一并判红就是产假红，而假红多了这条测试就废了。
    # 所以：标量不一致 = 失败；非标量不一致 = 计数 + 打印，供人工跟进。
    SCALARS = (str, bool, int, float)

    def test_全仓标量默认值一致(self):
        """核心：任何 skill 的**标量** default 都与 Python 签名相同。"""
        mismatches = []
        checked = 0
        non_scalar = []
        for name, ydefs in sorted(_yaml_defaults().items()):
            pydefs = _py_defaults(_module_of(name))
            if not pydefs:
                continue
            for pname, yval in sorted(ydefs.items()):
                if pname not in pydefs:
                    continue          # Python 签名里没这个参数，不归本条判
                checked += 1
                if pydefs[pname] == yval:
                    continue
                if isinstance(yval, self.SCALARS) and \
                        isinstance(pydefs[pname], self.SCALARS):
                    mismatches.append("%s.%s: YAML=%r  Python=%r"
                                      % (name, pname, yval, pydefs[pname]))
                else:
                    non_scalar.append("%s.%s: YAML=%r  Python=%r"
                                      % (name, pname, yval, pydefs[pname]))
        assert checked >= 5, \
            "只比到 %d 个参数 —— 比价逻辑多半没跑起来" % checked
        assert not mismatches, \
            "YAML 声明的标量默认值与代码不一致：\n  " + "\n  ".join(mismatches)
        # 非标量那批只登记不判红，但要让人看得见
        print("\n[待人工判断 · 非标量默认值] %d 处：\n  %s"
              % (len(non_scalar), "\n  ".join(non_scalar)))

    def test_非标量默认值保持在可跟进的数量内(self):
        """给上面那批留一个哨兵：真出问题时数量会变，而测试不会静默过期。"""
        n = len(_non_scalar_mismatches())
        assert n <= 12, \
            "非标量默认值不一致涨到 %d 处（之前登记 9 处）—— 逐个核对一遍" % n

    def test_paper_review的action默认是schema(self):
        """把起因那一条单独钉住，便于从失败信息里直接看出是它。"""
        py = _py_defaults("paper_review")
        assert py.get("action") == "schema", py.get("action")
        doc = yaml.safe_load(
            (SKILLS / "research" / "paper_review.yaml").read_text(encoding="utf-8"))
        got = ((doc.get("input_schema") or {}).get("properties") or {}) \
            .get("action", {}).get("default")
        assert got == "schema", \
            "paper_review.yaml 的 action default 应与代码一致（实际 %r）" % got


class TestNoSilentNoOutput:
    def test_省略action时不静默无产出(self, tmp_path):
        """行为侧：省略 action 且没给 review_json，必须**报错而不是返回空产出**。

        这条不是要它成功 —— 是要它**响亮地失败**。
        真正的缺陷是「YAML 说默认 generate、代码默认 schema，
        调用方以为会拿到 review，结果拿到一句 error」。
        默认值对齐之后，调用方按 schema 省略 action 仍会拿到这句 error，
        那是 schema 模式的正常语义（它要 review_json）；所以这里只钉
        「有 error、且没有假装成功的字段」。
        """
        from skills.research import paper_review
        out = paper_review.run(text="some paper text")
        assert isinstance(out, dict), out
        assert out.get("error"), \
            "省略 action 且无 review_json 时必须报错，实际返回 %r" % (out,)
        # 关键：不能同时给出「看起来成功」的字段
        for k in ("review", "markdown", "result", "valid"):
            assert k not in out or not out[k], \
                "一边报错一边又有 %r=%r —— 那是混合信号" % (k, out[k])
