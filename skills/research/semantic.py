r"""semantic routing — TF-IDF cosine similarity based skill routing.

不依赖外部 embedding 服务，适合离线或低延迟场景。

Usage:
    from skills.research.semantic import SemanticRouter
    router = SemanticRouter(skills=[{"name": "arxiv_search", "description": "..."}])
    results = router.route("搜索 transformer 论文")
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple
import logging
logger = logging.getLogger(__name__)

SKILL_NAME = "semantic"
SKILL_VERSION = "1.0.0"

# 懒加载 sklearn（避免启动时阻塞）
HAS_SKLEARN = None
_np = None
_TfidfVectorizer = None


def _ensure_sklearn():
    """确保 sklearn 已加载（懒加载）。"""
    global HAS_SKLEARN, _np, _TfidfVectorizer
    if HAS_SKLEARN is None:
        try:
            import numpy as np
            from sklearn.feature_extraction.text import TfidfVectorizer
            _np = np
            _TfidfVectorizer = TfidfVectorizer
            HAS_SKLEARN = True
        except ImportError:
            HAS_SKLEARN = False
    return HAS_SKLEARN


class SemanticRouter:
    """基于 TF-IDF + 余弦相似度的轻量语义路由。

    不依赖外部 embedding 服务，适合离线或低延迟场景。
    注意：TF-IDF 适合英文为主，中文需配合 jieba 分词。
    """

    def __init__(
        self,
        skills: Optional[List[Dict[str, str]]] = None,
        skills_dir: Optional[str] = None,
        max_features: int = 512,
        ngram_range: Tuple[int, int] = (1, 2),
    ):
        """初始化语义路由。

        Args:
            skills: skill 列表 [{"name": "...", "description": "..."}]
            skills_dir: 从 skills_dir 加载 registry.yaml 中所有 skill 的描述
            max_features: TF-IDF 最大特征数
            ngram_range: ngram 范围
        """
        if not _ensure_sklearn():
            raise ImportError("需要 scikit-learn: pip install scikit-learn")

        self.max_features = max_features
        self.ngram_range = ngram_range
        self._vectorizer = _TfidfVectorizer(
            max_features=max_features,
            ngram_range=ngram_range,
            lowercase=True,
            stop_words="english",
        )

        if skills_dir:
            self.skills = self._load_from_dir(skills_dir)
        elif skills:
            self.skills = skills
        else:
            self.skills = []

        self._build_index()

    def _load_from_dir(self, skills_dir: str) -> List[Dict[str, str]]:
        """从 skills_dir 加载所有 skill 的 name 和 description。"""
        from pathlib import Path
        import yaml

        skills = []
        skills_path = Path(skills_dir)

        # 尝试从 registry.yaml 加载
        registry_file = skills_path / "registry.yaml"
        if registry_file.exists():
            try:
                data = yaml.safe_load(registry_file.read_text(encoding="utf-8")) or {}
                for entry in data.get("skills", []):
                    yaml_file = skills_path / entry.get("file", "")
                    if yaml_file.exists():
                        skill_data = yaml.safe_load(yaml_file.read_text(encoding="utf-8")) or {}
                        skills.append({
                            "name": entry.get("name", ""),
                            "description": skill_data.get("description", ""),
                        })
            except Exception as _exc:
                logger.debug("Ignored error in %s: %s", __name__, _exc)

        # 如果 registry.yaml 为空，扫描所有 yaml 文件（含领域子包）
        if not skills:
            from skills.router_registry import SKILL_DOMAINS
            yaml_candidates = list(skills_path.glob("*.yaml"))
            for dom in SKILL_DOMAINS:
                dom_dir = skills_path / dom
                if dom_dir.is_dir():
                    yaml_candidates.extend(sorted(dom_dir.glob("*.yaml")))
            for yaml_file in yaml_candidates:
                if yaml_file.name == "registry.yaml":
                    continue
                try:
                    data = yaml.safe_load(yaml_file.read_text(encoding="utf-8")) or {}
                    name = data.get("name", yaml_file.stem)
                    desc = data.get("description", "")
                    if name:
                        skills.append({"name": name, "description": desc})
                except Exception as _exc:
                    logger.debug("Skipped item after error in skills/research/semantic.py:116: %s", _exc)
                    continue

        return skills

    def _build_index(self) -> None:
        """构建 TF-IDF 索引。"""
        if not self.skills:
            self._vectors = None
            return

        texts = [f"{s['name']} {s.get('description', '')}" for s in self.skills]
        self._vectors = self._vectorizer.fit_transform(texts)

    def add_skill(self, skill: Dict[str, str]) -> None:
        """动态添加 skill 并重建索引。"""
        self.skills.append(skill)
        self._build_index()

    def route(self, query: str, top_k: int = 3, min_score: float = 0.0) -> List[Dict[str, Any]]:
        """返回 top_k 个最匹配的 skill，按 score 降序。

        Args:
            query: 用户查询
            top_k: 返回数量上限
            min_score: 最低分数阈值（低于此不返回；0.0 仍过滤 score=0）

        Returns:
            [{"skill": "name", "description": "...", "score": float}, ...]
        """
        if not self.skills or self._vectors is None:
            return []

        q_vec = self._vectorizer.transform([query])
        scores = (self._vectors @ q_vec.T).toarray().flatten()

        # 排序并取 top_k
        # ⚠⚠ 2026-10-22 修：这里原来写的是 `np.argsort(...)`
        #   ⇒ 而本模块的 numpy 是 `_np`（`_ensure_sklearn()` 把它存进模块全局）
        #   ⇒ `np` **只在那一个函数里是局部名** ⇒ ⇒ **`route()` 一调就 NameError**
        #   ⇒ ⇒ 语义路由器的排序路径**从来没跑通过**。
        top_idx = _np.argsort(scores)[::-1][:top_k]

        # min_score=0.0 也过滤掉 score=0（无匹配）；用户想"完全无匹配时返回空"
        effective_min = max(min_score, 1e-12) if min_score == 0.0 else min_score

        results = []
        for i in top_idx:
            score = float(scores[i])
            if score < effective_min:
                break
            skill = self.skills[i]
            results.append({
                "skill": skill["name"],
                "description": skill.get("description", ""),
                "score": score,
            })

        return results

    def route_with_tags(
        self,
        query: str,
        tags: List[str],
        top_k: int = 3,
        tag_boost: float = 0.2,
    ) -> List[Dict[str, Any]]:
        """路由时额外考虑 tags 匹配，对命中 tag 的 skill 加分。

        Args:
            query: 用户查询
            tags: 当前上下文的 tags
            top_k: 返回数量
            tag_boost: 命中的 tag 每个加多少分
        """
        results = self.route(query, top_k=top_k * 2, min_score=0.0)

        for r in results:
            skill_tags = set()
            # 从 skill description 中提取可能的 tag（逗号分隔）
            if "description" in r:
                # 简化处理：不做复杂提取
                pass

        # Tag boost（简化版：按 name 包含 tag 关键词加分）
        for r in results:
            boost = 0.0
            for tag in tags:
                if tag.lower() in r["skill"].lower():
                    boost += tag_boost
            r["score"] = min(1.0, r["score"] + boost)
            r["tag_boost"] = boost

        # 重新排序
        results.sort(key=lambda x: x["score"], reverse=True)
        return results[:top_k]


def run(
    query: str,
    skills_dir: Optional[str] = None,
    top_k: int = 3,
) -> Dict[str, Any]:
    """语义路由入口。"""
    # ⚠⚠ 2026-10-22 修：这里原来写的是 `if not HAS_SKLEARN:` ——
    #   而 `HAS_SKLEARN` 的初值是 **None**（「还没试过」的哨兵值），
    #   ⇒ ⇒ `not None` 为真 ⇒ ⇒ **永远**走降级分支，
    #   哪怕本机装了 scikit-learn。
    # ⇒ ⇒ `semantic` 这个技能**从来没工作过**（而它登记在
    #   `skills/registry.yaml:121`，也有一份完整的技能元数据 yaml）。
    #
    # ⇒ ⇒ 必须**先真的去试一次**（`_ensure_sklearn()` 负责这件事，
    #   并把结果落成 True/False），再决定要不要降级。
    # ⚖ 这与 `SemanticRouter.__init__`（:60）用的是同一个函数 ⇒ 同一把尺子。
    if not _ensure_sklearn():
        return {
            "error": "需要 scikit-learn: pip install scikit-learn",
            "suggestion": "或使用 skills.router 的关键词路由作为 fallback",
        }

    try:
        router = SemanticRouter(skills_dir=skills_dir)
        results = router.route(query, top_k=top_k)
        return {
            "query": query,
            "count": len(results),
            "results": results,
        }
    except Exception as e:
        return {"error": str(e)}


# ────────────────────────── CLI ──────────────────────────


def main():
    import argparse
    import json
    from pathlib import Path

    ap = argparse.ArgumentParser(description=f"{SKILL_NAME} semantic router (v{SKILL_VERSION})")
    ap.add_argument("query", help="用户查询")
    ap.add_argument("--skills-dir", dest="skills_dir", help="skills 目录")
    ap.add_argument("--top-k", dest="top_k", type=int, default=3)
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    args = ap.parse_args()

    skills_dir = args.skills_dir or str(Path(__file__).resolve().parents[1])

    result = run(query=args.query, skills_dir=skills_dir, top_k=args.top_k)

    if "error" in result:
        print(f"❌ {result['error']}")
    elif args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"🔍 查询: {result['query']}\n")
        for r in result.get("results", []):
            score_bar = "█" * int(r["score"] * 10) + "░" * (10 - int(r["score"] * 10))
            print(f"  {r['skill']}")
            print(f"    匹配度: {score_bar} {r['score']:.3f}")
            if r.get("description"):
                print(f"    {r['description'][:60]}...")
            print()


if __name__ == "__main__":
    main()
