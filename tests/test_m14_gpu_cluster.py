"""M14 GPU 防封号规则和本机路由回归测试。"""
from __future__ import annotations

import json
import re
import subprocess
from time import perf_counter

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend.gpu_cluster_api import _redact_log, register_gpu_cluster_routes
from core.gpu_antiban import (
    build_compliant_launch,
    detect_zero_util_alerts,
    evaluate_preflight,
    is_blackwell_gpu,
    is_fast_gpu,
    parse_nvidia_smi_apps,
    parse_nvidia_smi_gpus,
    parse_training_metrics,
)

API = "/api/gpu-cluster"


def uuid(index):
    return f"GPU-00f90021-a8da-2428-6658-{index:012x}"


def card(index, name="NVIDIA A6000", *, used=0, free=24576, util=0):
    return {
        "index": index, "uuid": uuid(index), "name": name, "memory_total_mib": 49152,
        "memory_used_mib": used, "memory_free_mib": free, "utilization_gpu": util, "temperature_gpu": 39,
    }


def node(gpus, apps=(), **fields):
    return {"alias": "zju-46", "gpus": gpus, "apps": list(apps), **fields}


def codes(result):
    return {item["code"]: item["severity"] for item in result["violations"]}


@pytest.mark.parametrize("name", [
    "NVIDIA RTX PRO 6000 Blackwell Workstation Edition", "RTX PRO 6000D", "RTX PRO 5000",
    "NVIDIA H100 PCIe", "NVIDIA H20", "NVIDIA H200", "NVIDIA B200", "NVIDIA A100-SXM4-80GB",
    "NVIDIA GeForce RTX 4090", "NVIDIA GeForce RTX 5090",
])
def test_fast_gpus(name):
    assert is_fast_gpu(name)


@pytest.mark.parametrize("name", ["A6000", "RTX 3090", "V100", "L40", "T4", "H1000", "RTX PRO 4000"])
def test_slow_gpus(name):
    assert not is_fast_gpu(name)


@pytest.mark.parametrize("name", ["RTX PRO 6000", "RTX PRO 6000D", "RTX PRO 5000", "RTX 5090", "B200", "Blackwell"])
def test_blackwell_gpus(name):
    assert is_blackwell_gpu(name)
    assert not is_blackwell_gpu("RTX 4090")
    assert not is_blackwell_gpu("NVIDIA H200")


def test_csv_handles_missing_values_quoted_fields_and_noise():
    gpu_csv = f"""
index, uuid, name, memory.total, memory.used, memory.free, utilization.gpu, temperature.gpu
0, {uuid(0)}, NVIDIA H100, 81920, 4321, 77599, 0, 51
 1, {uuid(1)}, "GPU, test name", 24576, [N/A], [Not Supported], N/A, 40
broken row
"""
    gpu0, gpu1 = parse_nvidia_smi_gpus(gpu_csv)
    assert gpu0 == {
        "index": 0, "uuid": uuid(0), "name": "NVIDIA H100", "memory_total_mib": 81920,
        "memory_used_mib": 4321, "memory_free_mib": 77599, "utilization_gpu": 0,
        "temperature_gpu": 51, "is_fast": True, "is_blackwell": False,
    }
    assert gpu1["name"] == "GPU, test name"
    assert all(gpu1[name] is None for name in ("memory_used_mib", "memory_free_mib", "utilization_gpu"))
    output = f'{uuid(0)}, 1313, "/home/user/a,b", 4321\n{uuid(1)}, 1414, python, [N/A]'
    assert parse_nvidia_smi_apps(output) == [
        {"gpu_uuid": uuid(0), "pid": 1313, "process_name": "/home/user/a,b", "used_memory_mib": 4321},
        {"gpu_uuid": uuid(1), "pid": 1414, "process_name": "python", "used_memory_mib": None},
    ]


@pytest.mark.parametrize(("count", "limit"), [(1, 1), (2, 1), (3, 1), (4, 2), (6, 3), (8, 4)])
def test_node_quota_includes_each_of_my_running_gpus_once(count, limit):
    gpus = [card(index) for index in range(count)]
    apps = [{"gpu_uuid": uuid(0), "pid": pid} for pid in (13, 42)]
    snapshot = node(gpus, apps)
    result = evaluate_preflight(snapshot, [uuid(0)] * 2, "train", my_pids={13, 42})
    assert result["allowed"] is True
    assert result["half_quota_limit"] == limit
    if count > 1:
        others = [uuid(index) for index in range(1, limit + 1)]
        assert evaluate_preflight(snapshot, others, "train")["allowed"] is True
        assert codes(evaluate_preflight(snapshot, others, "train", my_pids={13, 42})) == {
            "NODE_HALF_QUOTA_EXCEEDED": "block",
        }


def test_banned_node_invalid_selection_and_cluster_cap():
    gpus = [card(0, "H20")]
    assert codes(evaluate_preflight(node(gpus, banned=True, ban_reason="隔离中"), [uuid(0)], "train")) == {
        "BANNED_NODE": "block",
    }
    for invalid in ("0", uuid(20), "GPU-1234", f"{uuid(0)};hostname"):
        assert codes(evaluate_preflight(node(gpus), [invalid], "train")) == {"INVALID_UUID": "block"}
    assert not evaluate_preflight(node(gpus), [], "train")["allowed"]
    assert evaluate_preflight(node(gpus), [uuid(0)], "train", 7)["allowed"]
    assert codes(evaluate_preflight(node(gpus), [uuid(0)], "train", 8)) == {
        "CLUSTER_FAST_CAP_EXCEEDED": "block",
    }


def test_cluster_fast_cap_counts_owned_and_selected_cards_once():
    gpus = [card(0, "H100", used=6000, util=50), card(1, "A100"), card(2), card(3)]
    apps = [{"gpu_uuid": uuid(0), "pid": 13}, {"gpu_uuid": uuid(0), "pid": 42}]
    snapshot = node(gpus, apps)
    extra = evaluate_preflight(snapshot, [uuid(1)], "train", 7, my_pids={13, 42})
    assert extra["selected_fast_count"] == 1
    assert codes(extra) == {"CLUSTER_FAST_CAP_EXCEEDED": "block"}
    same = evaluate_preflight(snapshot, [uuid(0)], "train", 7, my_pids={13, 42}, allow_coshare=True)
    assert same["selected_fast_count"] == 1
    assert same["allowed"] is True
    assert not codes(same)


def test_occupancy_coshare_and_eval_vram_thresholds():
    fast = card(0, "H100", used=500, free=6120, util=12)
    slow = card(1, used=499, free=32768)
    snapshot = node([fast, slow])
    assert codes(evaluate_preflight(snapshot, [uuid(0)], "train")) == {"GPU_OCCUPIED": "block"}
    assert evaluate_preflight(snapshot, [uuid(0)], "train", allow_coshare=True, requested_vram_mib=1000)["allowed"]
    assert codes(evaluate_preflight(snapshot, [uuid(0)], "train", allow_coshare=True, requested_vram_mib=1001)) == {
        "COSHARE_INSUFFICIENT_MARGIN": "block",
    }
    assert codes(evaluate_preflight(node([dict(fast, memory_free_mib=5119)]), [uuid(0)], "train",
                                    allow_coshare=True)) == {"COSHARE_INSUFFICIENT_MARGIN": "block"}
    fast["memory_used_mib"] = 0
    suggested = evaluate_preflight(snapshot, [uuid(0)], "eval", requested_vram_mib=24576)
    assert suggested["allowed"] and codes(suggested) == {"EVAL_ON_FAST_GPU": "warn"}
    assert not codes(evaluate_preflight(snapshot, [uuid(0)], "eval", requested_vram_mib=24577))
    slow["memory_free_mib"] = 1023
    assert not codes(evaluate_preflight(snapshot, [uuid(0)], "eval", requested_vram_mib=1024))
    fast["memory_used_mib"] = None
    assert codes(evaluate_preflight(snapshot, [uuid(0)], "train")) == {"GPU_TELEMETRY_UNAVAILABLE": "block"}


def test_zero_util_targets_real_thresholds_and_all_pids():
    gpus = [card(0, used=4096), card(1, used=4097, util=10),
            card(2, used=4097, util=9), card(3, used=16000, util=None)]
    apps = [{"gpu_uuid": uuid(2), "pid": pid} for pid in (99, 42, 99)]
    alerts = detect_zero_util_alerts(gpus, apps)
    assert len(alerts) == 1
    assert alerts[0]["gpu_uuid"] == uuid(2)
    assert alerts[0]["pids"] == [42, 99]
    assert alerts[0]["code"] == "ZERO_UTIL_BAN_RISK"
    assert alerts[0]["severity"] == "critical"
    assert "自己的空转任务" in alerts[0]["remediation"]
    verdict = evaluate_preflight(node(gpus, apps), [uuid(2)], "train", allow_coshare=True)
    assert codes(verdict) == {"ZERO_UTIL_BAN_RISK": "block"}
    assert verdict["zero_util_alerts"] == alerts


def test_launch_uses_exact_environment_detach_and_shell_quoting():
    gpus = [card(0, "RTX PRO 6000D"), card(1, "A6000")]
    launch = build_compliant_launch([uuid(0), uuid(1)], gpus, 'python train.py --title "run a"', "/home/zhourui/a b.log")
    assert launch.splitlines() == [
        "export CUDA_DEVICE_ORDER=PCI_BUS_ID",
        f'export CUDA_VISIBLE_DEVICES="{uuid(0)},{uuid(1)}"',
        "export VLLM_WORKER_MULTIPROC_METHOD=spawn",
        "export VLLM_USE_FLASHINFER_SAMPLER=0",
        "nohup setsid python train.py --title 'run a' > '/home/zhourui/a b.log' 2>&1 < /dev/null &",
    ]
    plain = build_compliant_launch([uuid(1)], gpus, "python train.py", "/home/lab/a.log", account="lab")
    assert "VLLM_USE_FLASHINFER_SAMPLER" not in plain
    for path in ("/tmp/a", "/home/zhourui2/a", "/home/zhourui/../other/log", "/home/zhourui", "a"):
        with pytest.raises(ValueError, match="/home/zhourui"):
            build_compliant_launch([uuid(0)], gpus, "python train.py", path)
    with pytest.raises(ValueError, match="UUID"):
        build_compliant_launch(["0"], gpus, "python train.py", "/home/zhourui/train.log")
    with pytest.raises(ValueError, match="管道和重定向"):
        build_compliant_launch([uuid(0)], gpus, "python train.py; echo next", "/home/zhourui/train.log")
    with pytest.raises(ValueError, match="可执行命令"):
        build_compliant_launch([uuid(0)], gpus, "CUDA_VISIBLE_DEVICES=0 python train.py", "/home/zhourui/train.log")


def test_training_metrics_mixed_frameworks_progress_non_finite_values_and_alerts():
    result = parse_training_metrics(
        "epoch 2 train_loss=0.38 val_loss=0.45\n"
        "step=100 loss: 0.421 O-IoU=0.712 V-IoU=0.68 R@1=0.42\n"
        "{'step': 200, 'loss': 0.32, 'acc': .89}\n"
        '{"step": 200, "loss": 0.31, "reward": 1.24, "eval_loss": 0.23, "acc": true}\n'
        "global_step=300 loss=1e999 reward=-1.2e-1 acc=nan train_loss_epoch=0.1\n"
        "Traceback (most recent call last):\nRuntimeError: CUDA out of memory\n"
        "Segmentation fault; cuInit failed; SIGKILL\n"
    )
    metrics = {item["name"]: item for item in result["series"]}
    assert metrics["loss"] == {
        "name": "loss", "points": [{"step": 100, "value": 0.421}, {"step": 200, "value": 0.31}],
        "latest": 0.31, "min": 0.31, "max": 0.421,
    }
    assert metrics["train_loss"]["points"] == [{"step": 2, "value": 0.38}]
    assert metrics["reward"]["latest"] == -0.12
    assert metrics["acc"]["latest"] == 0.89
    assert {"val_loss", "O-IoU", "V-IoU", "R@1", "eval_loss", "train_loss_epoch"} <= metrics.keys()
    assert result["alerts"] == ["Traceback", "RuntimeError", "CUDA out of memory", "Segmentation fault", "cuInit", "SIGKILL"]
    assert result["line_count"] == 8
    assert parse_training_metrics("loss=3\nloss=2")["series"][0]["points"] == [
        {"step": 1, "value": 3}, {"step": 2, "value": 2},
    ]


@pytest.fixture
def remote_logs():
    return {}


@pytest.fixture
def api(monkeypatch, tmp_path, remote_logs):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    calls = []

    def runner(argv, **kwargs):
        calls.append((argv, kwargs))
        alias, command = argv[8], argv[9:]
        if alias == "timeout":
            raise subprocess.TimeoutExpired(argv, kwargs["timeout"], stderr="secret=topsecret")
        if alias == "failed":
            return subprocess.CompletedProcess(argv, 1, "", "Permission denied: password=topsecret")
        if command[0] == "tail":
            output = remote_logs.get(command[-1], (
                "step=300 loss=0.25 token=abcdsecret\nTraceback: CUDA out of memory\n"
                "-----BEGIN OPENSSH PRIVATE KEY-----\nprivate-material\n-----END OPENSSH PRIVATE KEY-----"
            ))
            return subprocess.CompletedProcess(argv, 0, output, "")
        marker = re.search(r"__RA_[A-Z_]+__", command[0])[0]
        cards = (f"0, {uuid(0)}, RTX PRO 6000, 49152, 0, 49152, 0, 51\n"
                 f"1, {uuid(1)}, A6000, 49152, 8128, 41024, 0, 42\n")
        apps = f"{uuid(1)}, 1313, python, 8128\n"
        return subprocess.CompletedProcess(argv, 0, cards + f"\n{marker}\n" + apps, "")

    def resolve(alias):
        return {
            "zju-46": ("GPU46.LAB.TEST", "22"),
            "gpu46-alt": ("Gpu46.Lab.Test", 22),
            "gpu46-other-port": ("gpu46.lab.test", "2200"),
        }.get(alias, (alias, "22"))

    app = FastAPI()
    register_gpu_cluster_routes(app, ssh_runner=runner, ssh_target_resolver=resolve)
    return TestClient(app), calls, tmp_path


def save_nodes(client, *nodes):
    response = client.put(API + "/nodes", json={"nodes": list(nodes)})
    assert response.status_code == 200
    return response


def remote_log(client, alias, path="/home/zhourui/result.log"):
    return client.post(API + "/logs/parse", json={"node_alias": alias, "remote_path": path})


def preflight_body(alias):
    return {"node_alias": alias, "gpus": [card(0, "RTX PRO 6000")], "selected_uuids": [uuid(0)],
            "task_type": "train", "command": "python train.py", "log_path": "/home/zhourui/train.log", "banned": False}


def test_nodes_atomically_persist_and_bans_block_both_ssh_paths(api):
    client, calls, root = api
    initial = client.get(API + "/nodes")
    assert initial.headers["cache-control"] == "no-store"
    assert initial.json()["nodes"] == []
    assert initial.json()["rules_summary"]["cluster_fast_cap"] == 8
    saved = client.put(API + "/nodes", json={"nodes": [
        {"alias": "zju-46", "banned": True, "ban_reason": "隔离", "notes": "共享"},
        {"alias": "zju-47", "label": "评测", "default_log_path": "/home/zhourui/eval.log", "role_hint": "eval"},
    ]})
    assert saved.status_code == 200
    assert json.loads((root / "gpu_cluster_nodes.json").read_text())["nodes"] == saved.json()["nodes"]
    assert client.get(API + "/nodes").json() == saved.json()
    assert not list(root.glob("*.tmp"))
    assert client.put(API + "/nodes", json={"nodes": [{"alias": "z"}, {"alias": "Z"}]}).status_code == 422
    probe = client.post(API + "/nodes/ZJU-46/probe")
    logs = client.post(API + "/logs/parse", json={"node_alias": "zju-46", "remote_path": "/home/u/log"})
    for response in (probe, logs):
        assert response.status_code == 403
        assert response.headers["cache-control"] == "no-store"
        assert "严禁 SSH 探测或绕过" in response.json()["detail"]
    assert calls == []
    corrupt = root / "gpu_cluster_nodes.json"
    corrupt.write_text("broken")
    assert client.post(API + "/nodes/zju-46/probe").status_code == 503
    assert calls == []


def test_probe_uses_fixed_noninteractive_readonly_argv_and_structured_metrics(api):
    client, calls, _ = api
    save_nodes(client, {"alias": "zju-46"})
    response = client.post(API + "/nodes/zju-46/probe")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    result = response.json()
    assert result["half_quota_limit"] == 1
    assert [gpu["uuid"] for gpu in result["free_gpus"]] == [uuid(0)]
    assert result["zero_util_alerts"][0]["pids"] == [1313]
    argv, options = calls[0]
    assert argv[:9] == ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=6",
                        "-o", "StrictHostKeyChecking=accept-new", "--", "zju-46"]
    assert len(argv) == 10
    assert "--query-gpu=index,uuid,name,memory.total,memory.used,memory.free,utilization.gpu,temperature.gpu" in argv[9]
    assert "--query-compute-apps=gpu_uuid,pid,process_name,used_memory" in argv[9]
    assert options["shell"] is False and options["timeout"] == 12


def test_preflight_uses_persisted_ban_and_rejects_unusable_launch_paths(api):
    client, calls, _ = api
    body = preflight_body("zju-46")
    good = client.post(API + "/preflight", json=body).json()
    assert good["allowed"] and "VLLM_USE_FLASHINFER_SAMPLER=0" in good["launch_command"]
    bad_path = client.post(API + "/preflight", json=dict(body, log_path="/tmp/train.log")).json()
    assert not bad_path["allowed"] and bad_path["launch_command"] is None
    assert codes(bad_path) == {"INVALID_LAUNCH": "block"}
    client.put(API + "/nodes", json={"nodes": [{"alias": "zju-46", "banned": True, "ban_reason": "隔离"}]})
    banned = client.post(API + "/preflight", json=body).json()
    assert not banned["allowed"] and banned["launch_command"] is None
    assert codes(banned) == {"BANNED_NODE": "block"}
    assert calls == []


def test_ssh_bans_resolved_targets_before_registration_and_preserves_ports(api):
    client, calls, _ = api
    save_nodes(client, {"alias": "zju-46", "banned": True, "ban_reason": "整机隔离"},
               {"alias": "gpu46-alt"}, {"alias": "gpu46-other-port"})
    for alias in ("gpu46-alt", "gpu46.lab.test"):
        for response in (client.post(f"{API}/nodes/{alias}/probe"), remote_log(client, alias)):
            assert response.status_code == 403
            assert "严禁 SSH 探测或绕过" in response.json()["detail"]
        preflight = client.post(API + "/preflight", json=preflight_body(alias)).json()
        assert codes(preflight) == {"BANNED_NODE": "block"}
        assert "整机隔离" in preflight["violations"][0]["message"]
        assert preflight["launch_command"] is None
    for response in (client.post(API + "/nodes/not-saved/probe"), remote_log(client, "not-saved")):
        assert response.status_code == 404
        assert "未在本地配置中登记" in response.json()["detail"]
    assert calls == []
    assert client.post(API + "/nodes/gpu46-other-port/probe").status_code == 200
    assert calls[-1][0][8] == "gpu46-other-port"


def test_default_target_resolver_reads_local_config_and_falls_back(monkeypatch, tmp_path):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    config_calls = []

    def local_config(argv, **kwargs):
        assert argv[:3] == ["ssh", "-G", "--"]
        assert kwargs["shell"] is False
        alias = argv[3]
        config_calls.append(alias)
        if alias == "gpu46.lab.test":
            raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
        text = "ambiguous\n  HOSTNAME\t GPU46.Lab.Test  \nuser lab\n port \t0022\n"
        return subprocess.CompletedProcess(argv, 0, text, "")

    def runner(*args, **kwargs):
        pytest.fail("封禁目标不应执行远端 SSH")

    monkeypatch.setattr("app.backend.gpu_cluster_api.subprocess.run", local_config)
    app = FastAPI()
    register_gpu_cluster_routes(app, ssh_runner=runner)
    client = TestClient(app)
    save_nodes(client, {"alias": "zju-46", "banned": True})
    assert client.post(API + "/nodes/ZJU-46/probe").status_code == 403
    assert config_calls == []
    assert client.post(API + "/nodes/gpu46.lab.test/probe").status_code == 403
    assert config_calls == ["gpu46.lab.test", "zju-46"]


def test_paste_is_offline_and_remote_tail_is_read_only_and_redacted(api):
    client, calls, _ = api
    pasted = client.post(API + "/logs/parse", json={
        "log_text": 'step=42 val_loss=0.35 api_key=topsecret --password "hidden secret"',
    })
    assert pasted.json()["series"][0]["points"] == [{"step": 42, "value": 0.35}]
    assert "topsecret" not in pasted.text and "hidden secret" not in pasted.text
    assert calls == []
    save_nodes(client, {"alias": "zju-46"})
    remote = remote_log(client, "zju-46")
    assert remote.status_code == 200
    assert remote.headers["cache-control"] == "no-store"
    assert remote.json()["alerts"] == ["Traceback", "CUDA out of memory"]
    assert remote.json()["series"][0]["latest"] == 0.25
    assert "abcdsecret" not in remote.text and "private-material" not in remote.text
    assert calls[-1][0][9:] == ["tail", "-n", "300", "--", "/home/zhourui/result.log"]
    assert calls[-1][1]["shell"] is False
    oversize = client.post(API + "/logs/parse", json={"log_text": "训" * (512 * 1024 // 3 + 1)})
    assert oversize.status_code == 422
    assert "512 KiB" in oversize.text


def test_remote_log_redacts_before_byte_truncation(api, remote_logs):
    client, _, _ = api
    save_nodes(client, {"alias": "zju-46"})
    path = "/home/zhourui/big.log"
    private = "SENSITIVE_PRIVATE_KEY_BODY"
    remote_logs[path] = (
        "训" * (512 * 1024 // 3 + 10) + "\nstep=100 loss=1.25\n"
        "-----BEGIN OPENSSH PRIVATE KEY-----\n" + "ABCD" * (512 * 1024 // 4)
        + f"\n{private}\n-----END OPENSSH PRIVATE KEY-----\nstep=200 loss=0.25\n"
    )
    before_redaction = remote_logs[path].encode("utf-8")[-(512 * 1024):]
    assert b"-----BEGIN" not in before_redaction and private.encode() in before_redaction
    response = remote_log(client, "zju-46", path)
    assert response.status_code == 200
    payload = response.json()
    assert payload["truncated"] is True
    assert payload["series"][0]["points"] == [{"step": 100, "value": 1.25}, {"step": 200, "value": 0.25}]
    assert private not in payload["tail_excerpt"]
    assert "ABCDABCD" not in payload["tail_excerpt"]
    assert "\ufffd" not in payload["tail_excerpt"]


def test_remote_tail_redacts_orphan_private_key_end_at_start_and_after_previous_block(api, remote_logs):
    client, _, _ = api
    save_nodes(client, {"alias": "zju-46"})
    path = "/home/zhourui/partial.log"
    remote_logs[path] = (
        "Q1VUX1BSSVZBVEVfS0VZ\n-----END PRIVATE KEY-----\n"
        "-----BEGIN RSA PRIVATE KEY-----\nRkFMU0VfQk9EWQ==\n-----END RSA PRIVATE KEY-----\n"
        "QU5PVEhFUl9QQVJUSUFM\n-----END OPENSSH PRIVATE KEY-----\nstep=45 loss=0.4"
    )
    payload = remote_log(client, "zju-46", path).json()
    assert payload["tail_excerpt"].count("[REDACTED]") == 3
    assert payload["line_count"] == len(remote_logs[path].splitlines())
    for secret in ("Q1VUX1BSSVZBVEVfS0VZ", "RkFMU0VfQk9EWQ==", "QU5PVEhFUl9QQVJUSUFM"):
        assert secret not in payload["tail_excerpt"]
    assert payload["series"][0]["latest"] == 0.4


def test_ansi_colors_cannot_hide_credentials_in_log_excerpt(api):
    client, _, _ = api
    response = client.post(API + "/logs/parse", json={
        "log_text": "step=12 loss=0.8 api_key=\x1b[32msk-secret\x1b[0m "
        "tok\x1b[34men=\x1b[32mcolored-credential\x1b[0m",
    })
    assert response.status_code == 200
    excerpt = response.json()["tail_excerpt"]
    assert excerpt == "step=12 loss=0.8 [REDACTED] [REDACTED]"


def test_url_redaction_handles_colon_only_input_in_milliseconds():
    no_credentials = "https://" + ":" * 10_000 + "/metric"
    start = perf_counter()
    assert _redact_log(no_credentials) == no_credentials
    assert perf_counter() - start < 0.2
    assert _redact_log("https://user:pass@host/path") == "https://[REDACTED]@host/path"


def test_route_matching_errors_have_no_store_only_under_gpu_cluster_prefix(api):
    client, _, _ = api
    for response, status in ((client.post(API + "/nodes"), 405), (client.get(API + "/unknown"), 404),
                             (client.get(API), 404)):
        assert response.status_code == status
        assert response.headers["cache-control"] == "no-store"
    assert "cache-control" not in client.get(API + "-other").headers


@pytest.mark.parametrize("path", ["/tmp/a", "/home/u/../secret", "/home/u/a b", "/home/u/a;id",
                                  "/home/u/a|id", "/home/u/a$HOME", "/home/u/a\0b"])
def test_invalid_remote_paths_never_spawn_ssh(api, path):
    client, calls, _ = api
    assert client.post(API + "/logs/parse", json={"node_alias": "zju-46", "remote_path": path}).status_code == 422
    assert calls == []


def test_local_guards_validation_errors_and_ssh_diagnostics(api):
    client, calls, _ = api
    for headers in ({"Origin": "https://example.invalid"}, {"Sec-Fetch-Site": "same-site"},
                    {"X-Forwarded-For": "127.0.0.1"}, {"Host": "evil.invalid"}):
        denied = client.post(API + "/logs/parse", json={}, headers=headers)
        assert denied.status_code == 403
        assert denied.headers["cache-control"] == "no-store"
    same_origin = client.get(API + "/nodes", headers={"Origin": "http://testserver"})
    assert same_origin.status_code == 200
    off_host = TestClient(client.app, client=("192.0.2.5", 1234), base_url="http://localhost")
    assert off_host.get(API + "/nodes").status_code == 403
    for alias in ("-zju", "zju;topsecret", "zju|topsecret", "zju topsecret", "zju$topsecret"):
        invalid = client.put(API + "/nodes", json={"nodes": [{"alias": alias, "notes": "topsecret"}]})
        assert invalid.status_code == 422
        assert invalid.headers["cache-control"] == "no-store"
        assert "topsecret" not in invalid.text
        assert all(set(item) == {"loc", "msg", "type"} for item in invalid.json()["detail"])
    extra = client.post(API + "/logs/parse", json={"log_text": "", "topsecret": "topsecret"})
    assert extra.status_code == 422 and "topsecret" not in extra.text
    assert client.post(API + "/nodes/zju%3Btopsecret/probe").status_code == 422
    assert calls == []
    save_nodes(client, {"alias": "failed"}, {"alias": "timeout"})
    for alias, status in (("failed", 502), ("timeout", 504)):
        failure = client.post(API + f"/nodes/{alias}/probe")
        assert failure.status_code == status
        assert failure.headers["cache-control"] == "no-store"
        assert "topsecret" not in failure.text
