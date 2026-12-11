import math

import pytest
from fastapi.testclient import TestClient

from app.backend import chat
from app.backend.server import create_app
from core.assets import clawsgo_local
from skills import router_registry


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    cache = tmp_path_factory.mktemp("clawsgo-registry") / "registry.json"
    with pytest.MonkeyPatch.context() as mock:
        mock.setattr(router_registry, "_global_registry", None)
        mock.setattr(router_registry.SkillRouterRegistry, "_cache_paths",
                     lambda self, **opts: [str(cache)])
        yield TestClient(create_app(), base_url="http://127.0.0.1")


def run(client, name, **params):
    outcome = client.post("/api/skills/run/" + name, json=params)
    assert outcome.status_code == 200, outcome.text
    return outcome.json()


def test_builtin_skill_metadata_and_run_skip_full_discovery(monkeypatch, tmp_path):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(router_registry, "_global_registry", None)

    def full_discovery():
        pytest.fail("A single built-in ClawSGO request triggered full skill discovery")

    name = "clawsgo_sum_cubes"
    missing_dependencies = clawsgo_local.missing_dependencies
    checked = []

    def check_dependencies(workflow):
        checked.append(workflow.name)
        return missing_dependencies(workflow)

    monkeypatch.setattr(router_registry, "init_router_registry", full_discovery)
    monkeypatch.setattr(clawsgo_local, "missing_dependencies", check_dependencies)
    api = TestClient(create_app(), base_url="http://127.0.0.1")

    response = api.get(f"/api/skills/info/{name}")
    assert response.status_code == 200, response.text
    info = response.json()
    assert info["required_params"] == ["n"]
    assert info["required_params_source"] == "signature"
    assert info["category"] == "research"
    assert run(api, name)["missing_params"] == ["n"]
    result = run(api, name, n=10, unused=True)
    assert result["result"]["tables"][0]["rows"][0][1] == "3025"
    assert result["ignored_params"] == ["unused"]
    assert set(checked) == {name}
    assert router_registry._global_registry is None


def test_unavailable_builtin_skill_keeps_registry_error_response(monkeypatch, tmp_path):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    registry = router_registry.SkillRouterRegistry()
    registry.register("json_format", lambda: {})
    monkeypatch.setattr(router_registry, "init_router_registry", lambda: registry)
    monkeypatch.setattr(clawsgo_local, "missing_dependencies", lambda workflow: ["unavailable"])
    api = TestClient(create_app(), base_url="http://127.0.0.1")
    name = "clawsgo_compare_communities"

    response = api.get(f"/api/skills/info/{name}")
    assert response.status_code == 404
    error = {"error": f"Skill '{name}' not found"}
    assert response.json() == error
    assert run(api, name) == {**error, "available_skills": ["json_format"]}
    assert api.get("/api/skills/list").json() == {
        "count": 1, "skills": [{"name": "json_format", "category": "data"}],
    }


@pytest.mark.parametrize("workflow", clawsgo_local.WORKFLOWS, ids=lambda item: item.name)
def test_each_catalog_item_executes_via_nexus(client, workflow):
    rows = client.get("/api/assets/clawsgo-skills").json()
    public = next(row for row in rows["skills"] if row["name"] == workflow.name)
    assert public["reference"] == workflow.reference and public["sample"] == workflow.sample
    if not public["available"]:
        pytest.skip("本机缺少运行环境 " + ", ".join(public["missing_dependencies"]))
    params = dict(public["sample"])
    if workflow.name == "clawsgo_network_html":
        params["include_html"] = True
    result = run(client, workflow.name, **params)["result"]
    assert result["summary"] and result["tables"][0]["rows"]
    if workflow.name == "clawsgo_network_html":
        assert result["artifact"]["filename"] == "nexus-network.html"


def test_ols_estimates_and_hc3_against_known_small_design(client):
    pytest.importorskip("numpy")
    result = run(client, "clawsgo_robust_ols", csv_text="x,y\n0,1\n1,4\n2,2\n3,5\n4,3\n",
                 outcome="y", predictors="x")["result"]
    intercept, slope = result["tables"][0]["rows"]
    assert intercept[1] == pytest.approx(2)
    assert slope[1] == pytest.approx(0.5)
    assert slope[2] == pytest.approx(math.sqrt(29) / 7)
    assert [row[2] for row in result["tables"][2]["rows"]] == pytest.approx([-1, 1.5, -1, 1.5, -1])
    invalid = run(client, "clawsgo_robust_ols", csv_text="x,y\n2,1\n2,2\n2,3\n2,4\n",
                  outcome="y", predictors="x")
    assert "不可识别" in invalid["error"]


def test_coauthor_centrality_and_cleaning(client):
    pytest.importorskip("networkx")
    result = run(client, "clawsgo_coauthor_metrics",
                 csv_text="from,to\nA,B\nA,C\nA,D\nD,A\nB,B\n", source="from", target="to")["result"]
    assert result["tables"][0]["rows"][0] == ["A", 3, 1.0, 1.0]
    assert "3 条去重" in result["summary"] and "1 条自环" in result["summary"]


def test_louvain_and_leiden_cover_the_same_graph(client):
    workflow = next(item for item in clawsgo_local.WORKFLOWS if item.name == "clawsgo_compare_communities")
    if clawsgo_local.missing_dependencies(workflow):
        pytest.skip("本机 NetworkX 缺少社区算法")
    response = client.get("/api/skills/info/" + workflow.name)
    assert response.status_code == 200, response.text
    info = response.json()
    assert info["required_params"] == []
    assert info["required_params_source"] == "signature"
    assert info["inputs"]["seed"] == {"type": "integer", "required": False, "description": "随机种子"}

    result = run(client, workflow.name, seed=42)["result"]
    assert run(client, workflow.name)["result"] == result
    first, second = result["tables"][0]["rows"]
    assert [row[0] for row in (first, second)] == ["Louvain", "Leiden"]
    assert all(sum(map(int, row[3].split(" / "))) == 34 and 0 < row[2] < 1 for row in (first, second))
    assert run(client, workflow.name, seed=42)["result"] == result


def test_network_html_has_inert_input_and_no_external_imports(client):
    workflow = next(item for item in clawsgo_local.WORKFLOWS if item.name == "clawsgo_network_html")
    if clawsgo_local.missing_dependencies(workflow):
        pytest.skip("本机 NetworkX 缺少社区算法")
    result = run(client, workflow.name, csv_text='source,target\n"</script><img src=x>",乙\n',
                 include_html=True)["result"]
    html = result["artifact"]["content"]
    assert html.count("</script>") == 1 and "<img src=x>" not in html
    assert r"\u003c/script>" in html and '<script src=' not in html
    assert "定位节点" in html and "draw()" in html


def test_exact_cube_sum_and_normal_slash_command(client):
    response = client.get("/api/skills/info/clawsgo_sum_cubes")
    assert response.status_code == 200, response.text
    info = response.json()
    assert info["required_params"] == ["n"]
    assert info["required_params_source"] == "signature"
    assert info["inputs"]["n"]["required"] is True

    result = run(client, "clawsgo_sum_cubes", n="999999999999")["result"]
    assert result["tables"][0]["rows"][0][1] == str((999_999_999_999 * 500_000_000_000) ** 2)
    slash = chat.run_slash_command("clawsgo_sum_cubes", "10")
    assert slash["ok"] and "3025" in slash["markdown"] and "归纳" not in slash["summary"]


@pytest.mark.parametrize("seed", [0, 2**32 - 1])
def test_community_comparison_seed_bounds_are_reproducible(client, seed):
    workflow = next(item for item in clawsgo_local.WORKFLOWS if item.name == "clawsgo_compare_communities")
    if clawsgo_local.missing_dependencies(workflow):
        pytest.skip("本机缺少社区算法的计算后端")
    first = run(client, workflow.name, seed=seed)
    assert "result" in first, first
    assert run(client, workflow.name, seed=seed)["result"] == first["result"]
    assert all(sum(map(int, row[3].split(" / "))) == 34 for row in first["result"]["tables"][0]["rows"])


def test_old_networkx_requires_a_working_leiden_backend(client, monkeypatch):
    nx = pytest.importorskip("networkx")
    monkeypatch.setattr(nx, "__version__", "3.6.1")
    actual_import = clawsgo_local.import_module

    def import_without_backend(name):
        if name == "graspologic_native":
            raise ImportError("no Leiden backend in this fixture")
        return actual_import(name)

    monkeypatch.setattr(clawsgo_local, "import_module", import_without_backend)
    response = client.get("/api/assets/clawsgo-skills")
    assert response.status_code == 200, response.text
    details = next(row for row in response.json()["skills"] if row["name"] == "clawsgo_compare_communities")
    assert details["available"] is False
    assert details["missing_dependencies"] == ["graspologic_native.leiden"]


def test_missing_originals_do_not_claim_an_offline_catalog(client):
    data = client.get("/api/assets/clawsgo-skills").json()
    assert {row[0] for row in data["missing_packages"]} == {
        "团队官方技能", "主机自定义技能", "skills.sh 和 GitHub 来源的技能",
    }
    assert any("季节性 ARIMA" in row[1] for row in data["pending_examples"])
