"""ClawsGO 1.1.5 安装包中可核实的科研示例及 Nexus 的本地实现。"""
from __future__ import annotations

import csv
from dataclasses import dataclass
from importlib import import_module
from inspect import Parameter, signature
from io import StringIO
import json
import re
from typing import Callable

from packaging.version import Version


MAX_CSV_BYTES = 256 * 1024
_EDGE_CSV = "source,target\n甲,乙\n乙,丙\n甲,丙\n丙,丁\n丁,戊\n戊,己\n丁,己\n"
_OLS_CSV = "x,y\n0,1\n1,4\n2,4\n3,8\n4,8\n5,12\n"


def _read_csv(csv_text, max_rows):
    if not isinstance(csv_text, str) or len(csv_text.encode("utf-8")) > MAX_CSV_BYTES:
        raise ValueError("CSV 须为不超过 256 KiB 的 UTF-8 文本")
    try:
        reader = csv.reader(StringIO(csv_text.removeprefix("\ufeff")), strict=True)
        headers = [value.strip() for value in next(reader, [])]
        if not headers or any(not name or len(name) > 120 for name in headers):
            raise ValueError("CSV 第一行须包含非空列名")
        if len(headers) > 64 or len(set(headers)) != len(headers):
            raise ValueError("CSV 最多支持 64 个互不重复的列")
        rows = []
        for row in reader:
            if not row:
                continue
            if len(row) != len(headers):
                raise ValueError(f"CSV 第 {reader.line_num} 行的列数与表头不同")
            rows.append((reader.line_num, row))
            if len(rows) > max_rows:
                raise ValueError(f"这个技能最多处理 {max_rows} 条数据")
    except csv.Error as exc:
        raise ValueError("CSV 格式无法读取，请核对引号和分隔符") from exc
    if not rows:
        raise ValueError("CSV 须包含至少一条数据")
    return headers, rows


def _column(headers, name):
    if not isinstance(name, str) or name.strip() not in headers:
        raise ValueError(f"找不到指定列，可选列为 {'、'.join(headers)[:240]}")
    return headers.index(name.strip())


def _table(title, columns, rows):
    return {"title": title, "columns": columns, "rows": rows}


def _numbers(array):
    return [float(value) for value in array]


def robust_ols(csv_text: str, outcome: str, predictors: str):
    """普通最小二乘、HC3 稳健标准误和逐行残差诊断。"""
    import numpy as np

    headers, rows = _read_csv(csv_text, 2000)
    predictor_names = [name.strip() for name in predictors.split(",")] if isinstance(predictors, str) else []
    if not 1 <= len(predictor_names) <= 16 or len(set(predictor_names)) != len(predictor_names):
        raise ValueError("请填写 1 至 16 个互不重复的自变量列名，用逗号隔开")
    y_index = _column(headers, outcome)
    x_indexes = [_column(headers, name) for name in predictor_names]
    if y_index in x_indexes:
        raise ValueError("因变量不能同时作为自变量")
    if len(rows) <= len(x_indexes) + 1:
        raise ValueError("数据行数必须多于待估计系数个数")
    values = []
    for line, row in rows:
        try:
            parsed = [float(row[index]) for index in [y_index, *x_indexes]]
        except ValueError as exc:
            raise ValueError(f"CSV 第 {line} 行包含缺失值或非数字") from exc
        values.append(parsed)
    data = np.asarray(values)
    if not np.isfinite(data).all():
        raise ValueError("回归数据必须为有限数值")
    y = data[:, 0]
    x = np.column_stack((np.ones(len(y)), data[:, 1:]))
    try:
        with np.errstate(over="raise", invalid="raise", divide="raise"):
            # 通过 SVD 同时得到最小二乘估计、杠杆和 HC3 协方差所需的伪逆。
            u, singular, vt = np.linalg.svd(x, full_matrices=False)
            if singular[-1] <= max(x.shape) * np.finfo(float).eps * singular[0]:
                raise ValueError("设计矩阵不可识别，请移除常量列或线性相关的自变量")
            inverse = (vt.T / singular) @ u.T
            beta = inverse @ y
            fitted = x @ beta
            residual = y - fitted
            leverage = (u * u).sum(axis=1)
            if (1 - leverage <= 1e-10).any():
                raise ValueError("有观测的杠杆值为 1，无法估计 HC3 标准误")
            adjusted = inverse * (residual / (1 - leverage))
            standard_error = np.sqrt((adjusted * adjusted).sum(axis=1))
            squared_error = float(residual @ residual)
            centered = y - y.mean()
            total = float(centered @ centered)
            r2 = round(1 - squared_error / total, 10) if total > 0 else None
            rms = round(float(np.sqrt(squared_error / len(y))), 10)
    except (np.linalg.LinAlgError, FloatingPointError) as exc:
        raise ValueError("拟合数值不稳定，请检查异常量级或对数据重新缩放") from exc
    residual_rows = [
        [line, *_numbers([fit, error, hat])]
        for (line, _), fit, error, hat in zip(rows, fitted, residual, leverage)
    ]
    coefficients = [[name, estimate, se] for name, estimate, se in zip(
        ["截距", *predictor_names], _numbers(beta), _numbers(standard_error)
    )]
    return {
        "summary": f"已拟合 {len(y)} 行，给出 HC3 稳健标准误及逐行残差。",
        "tables": [
            _table("回归系数", ["项", "系数", "HC3 标准误"], coefficients),
            _table("拟合诊断", ["观测数", "R²", "残差均方根", "最大杠杆"],
                   [[len(y), r2, rms, round(float(leverage.max()), 10)]]),
            _table("残差与杠杆", ["CSV 行号", "拟合值", "残差", "杠杆"], residual_rows),
        ],
    }


def _read_graph(csv_text, source, target):
    import networkx as nx

    headers, rows = _read_csv(csv_text, 4000)
    start, end = _column(headers, source), _column(headers, target)
    if start == end:
        raise ValueError("源节点列和目标节点列须不同")
    graph = nx.Graph()
    skipped = 0
    for line, row in rows:
        a, b = row[start].strip(), row[end].strip()
        if not a or not b or max(len(a), len(b)) > 120:
            raise ValueError(f"CSV 第 {line} 行节点名须为 1 至 120 个字符")
        if a == b:
            skipped += 1
            continue
        graph.add_edge(a, b)
        if graph.number_of_nodes() > 240:
            raise ValueError("这个技能最多处理 240 个不同节点")
    if not graph.number_of_edges():
        raise ValueError("至少需要一条连接两个不同节点的边")
    return graph, skipped


def coauthor_metrics(csv_text: str, source: str = "source", target: str = "target"):
    import networkx as nx

    graph, skipped = _read_graph(csv_text, source, target)
    degree = nx.degree_centrality(graph)
    between = nx.betweenness_centrality(graph)
    rows = [[name, graph.degree(name), round(degree[name], 8), round(between[name], 8)] for name in
            sorted(graph, key=lambda node: (-degree[node], -between[node], node))[:10]]
    return {
        "summary": f"分析了 {len(graph)} 个节点和 {graph.number_of_edges()} 条去重的无向边，跳过 {skipped} 条自环。",
        "tables": [_table("中心性前 10 名", ["节点", "连接数", "度中心性", "中介中心性"], rows)],
    }


def _networkx_has_native_leiden(nx):
    return Version(nx.__version__) >= Version("3.7") and callable(
        getattr(nx.community, "leiden_communities", None)
    )


def _community_comparison_requirements():
    louvain = "networkx.algorithms.community.louvain_communities"
    try:
        import networkx as nx
    except (ImportError, OSError):
        return (louvain,)
    if _networkx_has_native_leiden(nx):
        return (louvain, "networkx.algorithms.community.leiden_communities")
    return (louvain, "graspologic_native.leiden")


def compare_communities(seed: int = 42):
    import networkx as nx

    seed = _integer(seed, label="随机种子", lower=0, upper=2**32 - 1)
    graph = nx.karate_club_graph()
    louvain = nx.community.louvain_communities(graph, seed=seed, weight="weight")
    if _networkx_has_native_leiden(nx):
        leiden = nx.community.leiden_communities(graph, seed=seed, weight="weight", metric="modularity")
        leiden_backend = "NetworkX"
    else:
        from graspologic_native import leiden as native_leiden

        edges = [(str(a), str(b), float(data["weight"])) for a, b, data in graph.edges(data=True)]
        _, memberships = native_leiden(edges, seed=seed, use_modularity=True)
        groups = {}
        for node in graph:
            groups.setdefault(memberships[str(node)], set()).add(node)
        leiden = list(groups.values())
        leiden_backend = "graspologic-native"
    scores = [[name, len(groups), round(nx.community.modularity(graph, groups, weight="weight"), 8),
               " / ".join(str(count) for count in sorted(map(len, groups), reverse=True))]
              for name, groups in (("Louvain", louvain), ("Leiden", leiden))]
    return {
        "summary": (f"用相同的 34 节点加权网络和随机种子 {seed} 比较两个算法的模块度。"
                    f"Leiden 由 {leiden_backend} 计算。"),
        "tables": [_table("空手道俱乐部网络", ["算法", "社区数", "模块度", "社区规模"], scores)],
    }


def network_html(csv_text: str, source: str = "source", target: str = "target", include_html: bool = False):
    import networkx as nx

    graph, skipped = _read_graph(csv_text, source, target)
    groups = nx.community.louvain_communities(graph, seed=42)
    groups = sorted(groups, key=lambda group: (-len(group), min(group)))
    community = {node: number for number, group in enumerate(groups) for node in group}
    counts = [[i + 1, len(group), "、".join(sorted(group)[:5])] for i, group in enumerate(groups)]
    result = {
        "summary": f"将 {len(graph)} 个节点分为 {len(groups)} 个社区。去重后有 {graph.number_of_edges()} 条边，跳过 {skipped} 条自环。",
        "tables": [_table("社区分组", ["社区", "节点数", "节点示例"], counts)],
    }
    if include_html is True:
        nodes = sorted(graph, key=lambda name: (community[name], name))
        indexes = {name: index for index, name in enumerate(nodes)}
        data = {"nodes": [{"name": name, "group": community[name], "degree": graph.degree(name)}
                          for name in nodes],
                "edges": [[indexes[a], indexes[b]] for a, b in graph.edges()]}
        result["artifact"] = {
            "filename": "nexus-network.html",
            "media_type": "text/html",
            "content": _NETWORK_HTML.replace("__NETWORK_DATA__", json.dumps(data, ensure_ascii=True).replace("<", "\\u003c")),
        }
    return result


def _integer(value, *, label, lower, upper):
    if type(value) is int:
        number = value
    elif isinstance(value, str) and re.fullmatch(r"[0-9]{1,12}", value.strip()):
        number = int(value.strip())
    else:
        raise ValueError(f"{label}须为整数")
    if not lower <= number <= upper:
        raise ValueError(f"{label}须在 {lower} 至 {upper} 之间")
    return number


def sum_of_cubes(n: int):
    n = _integer(n, label="上限 n", lower=1, upper=999_999_999_999)
    value = (n * (n + 1) // 2) ** 2
    return {
        "summary": f"1³ + ⋯ + {n}³ = {value}。",
        "tables": [_table("闭式", ["n", "∑ k³", "公式"], [[str(n), str(value), "[n(n+1)/2]²"]])],
        "details": [
            "n = 1 时，两边均为 1。",
            "设 S(k) = [k(k+1)/2]²。把 (k+1)³ 加到 S(k) 上，合并得到 [(k+1)(k+2)/2]²。",
            "因此对每个正整数 n，立方和等于前 n 个正整数之和的平方。",
        ],
    }


_NETWORK_HTML = """<!doctype html>
<html lang="zh-CN">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'">
<title>合作网络社区</title>
<style>
body{margin:0;padding:16px;background:#fff;color:#1b2432;font:14px system-ui,sans-serif}
header{display:flex;align-items:center;flex-wrap:wrap;gap:12px}
h1{font-size:18px;margin:0}select{max-width:100%;padding:5px}
canvas{display:block;width:100%;height:410px;margin-block:12px;border:1px solid #d4dbe5;border-radius:6px}
#legend{display:flex;flex-wrap:wrap;gap:8px;color:#344255}
#legend span{border-left:4px solid;padding-left:5px}
</style>
<header><h1>合作网络社区</h1><label>定位节点 <select id="selector"></select></label></header>
<canvas aria-label="用社区颜色区分节点的合作网络" role="img"></canvas>
<p id="info" role="status"></p><div id="legend" aria-label="社区图例"></div>
<script>
const data = __NETWORK_DATA__;
const canvas = document.querySelector('canvas'), context = canvas.getContext('2d');
const selector = document.getElementById('selector'), legend = document.getElementById('legend');
const info = document.getElementById('info'), points = [];
const color = group => 'hsl(' + ((group * 137.508 + 205) % 360) + ' 54% 45%)';
const groupSizes = new Map();
selector.add(new Option('全部节点', ''));
data.nodes.forEach((node, index) => {
  selector.add(new Option(node.name, String(index)));
  groupSizes.set(node.group, (groupSizes.get(node.group) || 0) + 1);
});
for (const [group,count] of groupSizes) {
  const label = document.createElement('span');
  label.style.borderColor = color(group);
  label.textContent = '社区 ' + (group + 1) + ' · ' + count;
  legend.append(label);
}
function draw() {
  const {width,height} = canvas.getBoundingClientRect();
  const dpr = devicePixelRatio || 1;
  canvas.width = Math.round(width*dpr); canvas.height = Math.round(height*dpr);
  context.scale(dpr,dpr);
  const active = selector.value === '' ? -1 : Number(selector.value);
  const rx = Math.max(1,width/2-24), ry = Math.max(1,height/2-24);
  data.nodes.forEach((node,index) => {
    const angle = Math.PI*2*index/data.nodes.length;
    points[index] = [width/2+Math.cos(angle)*rx, height/2+Math.sin(angle)*ry];
  });
  for (const [a,b] of data.edges) {
    context.strokeStyle = active === a || active === b ? '#455b77' : '#d4dbe5';
    context.beginPath(); context.moveTo(...points[a]); context.lineTo(...points[b]); context.stroke();
  }
  data.nodes.forEach((node,index) => {
    context.fillStyle = color(node.group);
    context.beginPath(); context.arc(...points[index], active === index ? 10 : 5, 0, Math.PI*2); context.fill();
  });
  const node = data.nodes[active];
  info.textContent = node ? node.name + ' · 社区 ' + (node.group + 1) + ' · ' + node.degree + ' 个相邻节点'
    : '选择或点击节点可以查看社区和相邻节点数。';
}
selector.addEventListener('change',draw);
canvas.addEventListener('click',event => {
  const r = canvas.getBoundingClientRect(), x = event.clientX-r.left, y = event.clientY-r.top;
  let distance = 14, selected = '';
  points.forEach(([a,b],index) => {
    const next = Math.hypot(x-a,y-b);
    if(next < distance){distance=next; selected=String(index);}
  });
  selector.value=selected; draw();
});
window.addEventListener('resize',draw);
draw();
</script>
</html>"""


@dataclass(frozen=True)
class LocalWorkflow:
    name: str
    title: str
    reference: str
    description: str
    run: Callable
    fields: tuple[dict, ...]
    sample: dict
    requirements: tuple[str, ...] | Callable[[], tuple[str, ...]] = ()


_EDGES = (
    {"key": "csv_text", "label": "CSV 边表", "type": "csv"},
    {"key": "source", "label": "源节点列", "type": "text"},
    {"key": "target", "label": "目标节点列", "type": "text"},
)
_EDGES_SAMPLE = {"csv_text": _EDGE_CSV, "source": "source", "target": "target"}
WORKFLOWS = (
    LocalWorkflow("clawsgo_robust_ols", "CSV 稳健线性回归", "Statsmodels · CSV 的 OLS 示例",
                  "拟合线性回归，输出 HC3 稳健标准误和残差诊断。", robust_ols,
                  ({"key": "csv_text", "label": "CSV 数据", "type": "csv"},
                   {"key": "outcome", "label": "因变量列", "type": "text"},
                   {"key": "predictors", "label": "自变量列，用逗号隔开", "type": "text"}),
                  {"csv_text": _OLS_CSV, "outcome": "y", "predictors": "x"}, ("numpy",)),
    LocalWorkflow("clawsgo_coauthor_metrics", "合作网络中心性", "NetworkX · 合作者边表示例",
                  "从边表计算度中心性和中介中心性，列出前 10 个节点。", coauthor_metrics,
                  _EDGES, _EDGES_SAMPLE, ("networkx",)),
    LocalWorkflow("clawsgo_compare_communities", "Louvain 与 Leiden 对比", "NetworkX · 空手道俱乐部示例",
                  "在同一张加权示例网络上比较社区数、社区规模和模块度。", compare_communities,
                  ({"key": "seed", "label": "随机种子", "type": "number"},),
                  {"seed": 42}, _community_comparison_requirements),
    LocalWorkflow("clawsgo_network_html", "社区交互网络图", "NetworkX · 交互式 HTML 示例",
                  "从边表划分社区，生成可定位节点、按社区着色的 HTML 图。", network_html,
                  _EDGES, _EDGES_SAMPLE, ("networkx", "networkx.algorithms.community.louvain_communities")),
    LocalWorkflow("clawsgo_sum_cubes", "立方和与归纳验证", "SymPy · 立方和示例",
                  "计算任意正整数上限的精确立方和，并给出归纳推导。", sum_of_cubes,
                  ({"key": "n", "label": "上限 n", "type": "number"},), {"n": 10}),
)


def missing_dependencies(workflow):
    missing = []
    requirements = workflow.requirements() if callable(workflow.requirements) else workflow.requirements
    for name in requirements:
        path, dot, member = name.rpartition(".")
        try:
            module = import_module(path if dot else name)
            if dot and not callable(getattr(module, member, None)):
                missing.append(name)
        except (ImportError, OSError):
            missing.append(name)
    return missing


MISSING_PACKAGES = (
    ("团队官方技能", "本机安装包通过团队接口读取清单。原始 SKILL.md、脚本和逐项名称均未找到。"),
    ("主机自定义技能", "本机安装包通过主机接口读取已安装技能。原始技能目录和清单均未找到。"),
    ("skills.sh 和 GitHub 来源的技能", "安装包提供搜索和安装入口。已安装的仓库标识和完整技能包均未找到。"),
)

PENDING_EXAMPLES = (
    ("Statsmodels", "季节性 ARIMA 预测、Titanic 逻辑回归", "缺相应统计运行环境和示例数据。"),
    ("scikit-learn", "五折模型比较、K-means 轮廓分析、缺失值填补与独热编码", "缺 scikit-learn 运行环境。"),
    ("Python", "Excel 两组检验、随机森林 AUC、Logistic 增长曲线与置信带", "缺 Excel 读取或 SciPy、scikit-learn 运行环境。"),
    ("Pandoc", "Markdown 与 BibTeX 转 Word、Word 转 LaTeX", "缺 Pandoc 和原示例使用的转换配置。"),
    ("SymPy", "双摆的欧拉–拉格朗日方程推导", "缺 SymPy 运行环境。"),
)


def workflow_catalog():
    items = []
    for item in WORKFLOWS:
        missing = missing_dependencies(item)
        items.append({
            "name": item.name, "title": item.title, "reference": item.reference, "description": item.description,
            "fields": item.fields, "sample": item.sample,
            "available": not missing, "missing_dependencies": missing,
        })
    return {"skills": items, "missing_packages": MISSING_PACKAGES, "pending_examples": PENDING_EXAMPLES}


def register_workflows(registry, *, name: str | None = None) -> int:
    count = 0
    for item in WORKFLOWS:
        if name is not None and item.name != name:
            continue
        if missing_dependencies(item):
            continue
        parameters = signature(item.run).parameters
        inputs = {
            field["key"]: {
                "type": "integer" if field["type"] == "number" else "string",
                "required": parameters[field["key"]].default is Parameter.empty,
                "description": field["label"],
            }
            for field in item.fields
        }
        registry.register(item.name, item.run, {
            "description": item.description, "title": item.title, "reference": item.reference,
            "inputs": inputs,
            "required_params": sorted(name for name, spec in inputs.items() if spec["required"]),
            "required_params_source": "signature",
        })
        count += 1
    return count
