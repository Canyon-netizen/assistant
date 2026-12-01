"""M14 GPU 防封号规则和本机路由回归测试。"""
from __future__ import annotations

import asyncio
import errno
import json
import os
import re
import subprocess
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from threading import Barrier, Event
from time import perf_counter

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.backend import gpu_cluster_api
from app.backend.gpu_cluster_api import _redact_log, register_gpu_cluster_routes
from core import gpu_antiban
from core.gpu_antiban import (
    build_compliant_launch,
    detect_zero_util_alerts,
    evaluate_preflight,
    identify_own_gpu_usage,
    is_blackwell_gpu,
    is_fast_gpu,
    parse_nvidia_smi_apps,
    parse_nvidia_smi_gpus,
    parse_process_owners,
    parse_ssh_config_hosts,
    parse_training_metrics,
    summarize_cluster_overview,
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


def test_parse_process_owners_ignores_bad_lines_and_preserves_user_spelling():
    assert parse_process_owners("""
        登录消息
        __USER__=
        __USER__=two names
        __USER__=LabUserWithALongName
        __UID__=-1
        __UID__=0
        41 0
        52 1005
        pid euid
        0 1005
        -56 1005
        57 -1
        58 longuser+
        61 1 extra
        72
    """) == ("LabUserWithALongName", 0, {41: 0, 52: 1005})
    assert parse_process_owners("1 1005\n") == (None, None, {1: 1005})


def test_identify_own_gpu_usage_combines_process_owners_and_explicit_pids():
    gpus = [card(10, "H100"), card(11), card(12, "RTX 4090")]
    apps = [
        {"gpu_uuid": uuid(10).upper(), "pid": 41}, {"gpu_uuid": uuid(10), "pid": 42},
        {"gpu_uuid": uuid(11), "pid": 41}, {"gpu_uuid": uuid(12), "pid": 52},
        {"gpu_uuid": uuid(12), "pid": 63},
    ]
    assert identify_own_gpu_usage(gpus, apps, 0, {41: 0, 42: 0, 63: 1005}, {52, 99}) == {
        "own_pids": [41, 42, 52], "own_gpu_uuids": [uuid(i).lower() for i in (10, 11, 12)],
        "own_fast_gpu_uuids": [uuid(i).lower() for i in (10, 12)],
        "unknown_owner_pids": [], "owner_complete": True,
    }
    assert identify_own_gpu_usage(gpus, apps, None, {}) == {
        "own_pids": [], "own_gpu_uuids": [], "own_fast_gpu_uuids": [],
        "unknown_owner_pids": [41, 42, 52, 63], "owner_complete": False,
    }
    mixed = identify_own_gpu_usage(gpus, apps, 0, {41: 0, 63: 1005}, {52})
    assert mixed["own_pids"] == [41, 52]
    assert mixed["unknown_owner_pids"] == [42]
    assert mixed["owner_complete"] is False
    without_uid = identify_own_gpu_usage(gpus, apps, None, {41: 0, 63: 1005}, {52})
    assert without_uid["own_pids"] == [52]
    assert without_uid["unknown_owner_pids"] == [41, 42, 63]
    assert identify_own_gpu_usage(gpus, [], None, {})["owner_complete"] is True


def test_cluster_summary_deduplicates_uuid_and_uses_per_alias_set_difference():
    busy = card(10, "H100", used=8128)
    old_free = {**card(10, "H100"), "uuid": uuid(10).lower()}
    slow = card(11)
    fast = card(12, "RTX 4090", used=500, util=90)
    alerts = detect_zero_util_alerts([busy], [{"gpu_uuid": uuid(10), "pid": 41}])
    summary = summarize_cluster_overview([
        {"node_alias": "first", "status": "ok", "gpus": [busy, slow],
         "own_fast_gpu_uuids": [uuid(10)], "zero_util_alerts": alerts},
        {"node_alias": "same-machine", "status": "ok", "gpus": [old_free, slow],
         "own_fast_gpu_uuids": [], "unknown_owner_pids": [41], "owner_complete": False},
        {"node_alias": "other", "status": "ok", "gpus": [fast, card(13, "H200")],
         "own_fast_gpu_uuids": [uuid(12)]},
        {"node_alias": "locked", "status": "banned", "gpus": [card(14, "H100")]},
        {"node_alias": "broken", "status": "failed"},
        {"node_alias": "missing", "status": "unregistered"},
    ])
    assert summary == {
        "probed_nodes": 3, "failed_nodes": 2, "banned_nodes": 1,
        "total_gpus": 4, "free_gpus": 2, "total_fast_gpus": 3, "free_fast_gpus": 1,
        "own_fast_uuids": [uuid(10).lower(), uuid(12).lower()], "own_fast_gpus_total": 2,
        "cluster_fast_cap": 8, "own_fast_remaining": 6, "own_fast_over_cap": False,
        "other_nodes_fast_count_by_alias": {"first": 1, "same-machine": 1, "other": 1},
        "owner_complete": False, "unknown_owner_pids_by_alias": {"same-machine": [41]},
        "zero_util_alerts": [{**alerts[0], "node_alias": "first"}],
    }


@pytest.mark.parametrize("count", [8, 9])
def test_cluster_summary_clamps_remaining_and_only_warns_above_cap(count):
    gpus = [card(index, "A100", used=500) for index in range(count)]
    summary = summarize_cluster_overview([{
        "node_alias": "fast", "status": "ok", "gpus": gpus,
        "own_fast_gpu_uuids": [gpu["uuid"] for gpu in gpus],
    }])
    assert summary["own_fast_remaining"] == 0
    assert summary["own_fast_over_cap"] is (count > 8)
    assert summary["other_nodes_fast_count_by_alias"] == {"fast": 0}


def test_same_physical_card_with_unknown_ownership_at_one_alias_is_not_another_node_card():
    gpu = card(10, "H100")
    summary = summarize_cluster_overview([
        {"node_alias": "A", "status": "ok", "gpus": [gpu], "own_fast_gpu_uuids": [gpu["uuid"]]},
        {"node_alias": "B", "status": "ok", "gpus": [{**gpu, "uuid": gpu["uuid"].lower()}],
         "own_fast_gpu_uuids": [], "owner_complete": False, "unknown_owner_pids": [41]},
    ])
    assert summary["own_fast_gpus_total"] == 1
    assert summary["other_nodes_fast_count_by_alias"]["B"] == 0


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
        if alias == "with-owners":
            apps += (f"{uuid(0)}, 2020, python, 800\n{uuid(0)}, 3030, python, 1024\n"
                     "\n__RA_GPU_PROC_OWNERS__\n__USER__=long_ssh_account\n__UID__=1001\n"
                     "1313 1001\n2020 1001\n3030 1002\nbad line\n")
        elif alias == "legacy-no-apps":
            apps = ""
        return subprocess.CompletedProcess(argv, 0, cards + f"\n{marker}\n" + apps, "")

    def resolve(alias):
        return {
            "zju-46": ("GPU46.LAB.TEST", "22"),
            "gpu46-alt": ("Gpu46.Lab.Test", 22),
            "gpu46-other-port": ("gpu46.lab.test", "2200"),
        }.get(alias, (alias, "22"))

    app = FastAPI()
    register_gpu_cluster_routes(
        app, ssh_runner=runner, ssh_target_resolver=resolve, ssh_config_path=tmp_path / "ssh" / "config",
    )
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


def test_ssh_config_discovery_requires_strict_local_consent_before_io(api, monkeypatch):
    client, calls, _ = api

    def unexpected_io(*args, **kwargs):
        pytest.fail("未授权的发现请求触碰了文件系统")

    monkeypatch.setattr("app.backend.gpu_cluster_api._config_lock", unexpected_io)
    monkeypatch.setattr("app.backend.gpu_cluster_api.read_ssh_config", unexpected_io)
    url = API + "/ssh-config/discover"
    denied = client.post(url, json={"consent": False})
    assert denied.status_code == 403
    assert denied.headers["cache-control"] == "no-store"
    assert denied.json()["detail"] == "请先明确授权后，再只读解析本机 ~/.ssh/config。"
    for headers in ({"Origin": "https://example.test"}, {"Sec-Fetch-Site": "same-site"},
                    {"Host": "nonlocal.test"}, {"X-Forwarded-For": "127.0.0.1"}):
        response = client.post(url, json={"consent": True}, headers=headers)
        assert response.status_code == 403
        assert response.headers["cache-control"] == "no-store"
    for body in ({}, {"consent": 1}, {"consent": True, "include_git_hosts": "true"},
                 {"consent": True, "config_path": "/private/path"}):
        response = client.post(url, json=body)
        assert response.status_code == 422
        assert response.headers["cache-control"] == "no-store"
        assert "/private/path" not in response.text
    assert calls == []


def test_missing_ssh_config_discovery(api):
    client, calls, _ = api
    response = client.post(API + "/ssh-config/discover", json={"consent": True})
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {
        "status": "ok", "source_summary": "~/.ssh/config", "config_exists": False,
        "candidates": [], "filtered_git_count": 0,
    }
    assert calls == []


def test_ssh_config_hosts_order_first_values_and_match_isolation(tmp_path):
    config = tmp_path / "config"
    config.write_text(
        'Port = 0022\n'
        'Host zju-* !zju-skip\n'
        '  User = cluster\n'
        '  ProxyJump bastion\n'
        'hOsT= "ZJU-46" zju-47 zju-skip !excluded zju-? -invalid "bad alias" ' + 'x' * 65 + '\n'
        '  HostName="gpu.example.test" # inline comment\n'
        '  User="later"\n'
        '  ProxyJump later-hop\n'
        'Match exec "ignored"\n'
        '  HostName ignored.example.test\n'
        '  User ignored\n'
        '  Include ignored.conf\n'
        'Host zju-46 fresh\n'
        '  HostName later.example.test\n'
        'Host *\n'
        '  User fallback\n'
        '  ProxyJump fallback-hop\n'
        'Host after-star\n'
        '  User too-late\n',
        encoding="utf-8",
    )
    (tmp_path / "ignored.conf").write_text("Host match-only\n", encoding="utf-8")
    result = parse_ssh_config_hosts(config)
    assert result["config_exists"] is True
    entries = {entry["alias"]: entry for entry in result["candidates"]}
    assert list(entries) == ["ZJU-46", "zju-47", "zju-skip", "fresh", "after-star"]
    assert entries["ZJU-46"] == {
        "alias": "ZJU-46", "hostname": "gpu.example.test", "user": "later", "port": "22",
        "proxy_jump": "later-hop", "is_git_host": False, "target_uncertain": True,
    }
    assert entries["zju-47"]["hostname"] == "gpu.example.test"
    assert entries["zju-47"]["user"] == "cluster"
    assert entries["zju-47"]["proxy_jump"] == "bastion"
    assert entries["zju-skip"]["user"] == "later"
    assert entries["fresh"]["hostname"] == "later.example.test"
    assert entries["fresh"]["proxy_jump"] == "fallback-hop"
    assert entries["after-star"]["user"] == "fallback"


def test_ssh_config_includes_are_sorted_relative_bounded_and_confined(tmp_path, monkeypatch):
    root = tmp_path / ".ssh"
    root.mkdir()
    parts = root / "parts"
    parts.mkdir()
    config = root / "config"
    config.write_text(
        "Include ../outside.conf parts/outside.conf parts/symlink-loop.conf parts/large.conf parts/\n"
        "Include external/*.conf ../outside*.conf\n"
        "Include ~/.ssh/parts/[12].conf\n"
        "Host conditional\nInclude scoped.conf\nPort 2200\nHost root-tail\n",
        encoding="utf-8",
    )
    outside = tmp_path / "outside.conf"
    outside.write_text("Host outside\n", encoding="utf-8")
    (root / "external").symlink_to(tmp_path, target_is_directory=True)
    (parts / "outside.conf").symlink_to(outside)
    (parts / "symlink-loop.conf").symlink_to("symlink-loop.conf")
    (parts / "2.conf").write_text("Host second common\n User two\n", encoding="utf-8")
    (parts / "1.conf").write_text("Include nested.conf config\nHost first common\n User one\n", encoding="utf-8")
    (parts / "large.conf").write_text("Host oversized\n" + "#" * 512, encoding="utf-8")
    (root / "nested.conf").write_text("Host nested\n", encoding="utf-8")
    (root / "scoped.conf").write_text("Host *\n HostName only-conditional.test\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(tmp_path))
    def aliases(**limits):
        result = parse_ssh_config_hosts(config, **limits)
        return {entry["alias"]: entry for entry in result["candidates"]}

    entries = aliases(max_bytes=256)
    assert list(entries) == ["nested", "first", "common", "second", "conditional", "root-tail"]
    assert entries["common"]["user"] == "one"
    assert entries["conditional"]["hostname"] == "only-conditional.test"
    assert entries["conditional"]["port"] == "2200"
    assert "hostname" not in entries["root-tail"]
    assert list(aliases(max_depth=1, max_bytes=256)) == ["first", "common", "second", "conditional", "root-tail"]
    assert list(aliases(max_files=2, max_bytes=256)) == ["conditional", "root-tail"]
    assert list(aliases(max_bytes=10)) == []


@pytest.mark.skipif(not gpu_antiban._ANCHORED_OPEN or not hasattr(os, "mkfifo"), reason="需要本机 dir_fd 和 FIFO")
def test_ssh_include_uses_anchored_nonblocking_open_and_rejects_path_swap(tmp_path, monkeypatch):
    root = tmp_path / "ssh"
    root.mkdir()
    parts = root / "parts"
    parts.mkdir()
    config = root / "config"
    config.write_text("Include parts/*.conf outside.conf\nHost safe\n", encoding="utf-8")
    outside = tmp_path / "outside.conf"
    outside.write_text("Host forbidden\n", encoding="utf-8")
    (root / "outside.conf").symlink_to(outside)
    os.mkfifo(parts / "fifo.conf")
    swapped = parts / "swapped.conf"
    swapped.write_text("Host old-file\n", encoding="utf-8")
    original_open = os.open
    opened = []

    def controlled_open(path, flags, *args, **kwargs):
        if path == "parts":
            assert kwargs["dir_fd"] is not None
            assert flags & os.O_NOFOLLOW and flags & os.O_DIRECTORY
        if path in {"fifo.conf", "swapped.conf"}:
            assert kwargs["dir_fd"] is not None
            assert flags & os.O_NOFOLLOW and flags & os.O_NONBLOCK
        if path == "swapped.conf":
            swapped.unlink()
            swapped.symlink_to(outside)
        assert path not in {outside, "outside.conf"}
        fd = original_open(path, flags, *args, **kwargs)
        opened.append(fd)
        return fd

    with monkeypatch.context() as patch:
        patch.setattr(gpu_antiban.os, "open", controlled_open)
        entries = parse_ssh_config_hosts(config)["candidates"]
        for fd in set(opened):
            with pytest.raises(OSError) as exc:
                os.fstat(fd)
            assert exc.value.errno == errno.EBADF
    assert [entry["alias"] for entry in entries] == ["safe"]


def test_ssh_include_fallback_skips_symlinks_outside_and_nonregular_files(tmp_path, monkeypatch):
    root = tmp_path / "ssh"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.write_text("Host forbidden\n", encoding="utf-8")
    (root / "outside").symlink_to(outside)
    (root / "directory").mkdir()
    (root / "inside").write_text("Host included\n", encoding="utf-8")
    config = root / "config"
    config.write_text("Include outside directory inside\n", encoding="utf-8")
    monkeypatch.setattr(gpu_antiban, "_ANCHORED_OPEN", False)
    assert [entry["alias"] for entry in parse_ssh_config_hosts(config)["candidates"]] == ["included"]


def test_ssh_includes_reapply_cached_inode_and_discard_unreachable_or_wrong_case_hosts(tmp_path, monkeypatch):
    config = tmp_path / "config"
    fragment = tmp_path / "common.conf"
    fragment.write_text(
        "Port 2201\nHostName gpu.lab.test\nInclude loop.conf\n"
        "Host dev-1 PROD-1 !prod-denied prod-denied prod-3\n User scoped\n",
        encoding="utf-8",
    )
    os.link(fragment, tmp_path / "common-again.conf")
    config.write_text(
        "Host prod-1\n Include common.conf\n"
        "Host prod-2\n Include common-again.conf\n"
        "Host prod-*\n Include common.conf\n"
        "Host !zju-1 zju-1\n User no\n"
        "Host ZJU-2\n User upper\n"
        "Host zju-2\n User lower\n",
        encoding="utf-8",
    )
    os.link(config, tmp_path / "loop.conf")
    underlying_fdopen = os.fdopen
    reads = []

    def track_read(fd, *args, **kwargs):
        reads.append(os.fstat(fd).st_ino)
        return underlying_fdopen(fd, *args, **kwargs)

    monkeypatch.setattr(gpu_antiban.os, "fdopen", track_read)
    result = parse_ssh_config_hosts(config)
    assert not result.get("truncated")
    entries = {entry["alias"]: entry for entry in result["candidates"]}
    assert list(entries) == ["prod-1", "prod-2", "prod-3", "ZJU-2"]
    assert entries["ZJU-2"]["user"] == "upper"
    assert entries["prod-3"]["user"] == "scoped"
    for alias in ("prod-1", "prod-2", "prod-3"):
        assert entries[alias]["hostname"] == "gpu.lab.test"
        assert entries[alias]["port"] == "2201"
    assert reads == [config.stat().st_ino, fragment.stat().st_ino]


def test_ssh_include_directory_entry_and_expansion_budgets_stop_work(tmp_path, monkeypatch):
    parts = tmp_path / "parts"
    parts.mkdir()
    for i in range(12):
        (parts / f"{i:02}.conf").write_text(f"Host included-{i}\n", encoding="utf-8")
    config = tmp_path / "config"
    config.write_text("Include parts/*.conf\nHost root\n", encoding="utf-8")
    real_scan = os.scandir
    scanned = []

    @contextmanager
    def counted_scan(directory):
        with real_scan(directory) as stream:
            def count_entries():
                for child in stream:
                    scanned.append(child.name)
                    yield child

            yield count_entries()

    with monkeypatch.context() as patch:
        patch.setattr(gpu_antiban.os, "scandir", counted_scan)
        result = parse_ssh_config_hosts(config, max_entries=4)
    assert len(scanned) == 4
    assert result["truncated"] and result["truncated_reason"] == "max_entries"
    assert [entry["alias"] for entry in result["candidates"]] == ["root"]
    result = parse_ssh_config_hosts(config, max_expansions=3)
    assert result["truncated"] and result["truncated_reason"] == "max_expansions"
    assert [entry["alias"] for entry in result["candidates"]] == ["included-0", "included-1", "root"]
    assert all(entry["target_uncertain"] for entry in result["candidates"])


def test_ssh_candidate_and_wildcard_rule_budgets_are_independent(tmp_path):
    config = tmp_path / "config"
    config.write_text(
        "".join(f"Host name-{i}*\n User fallback\n" for i in range(10))
        + "".join(f"Host gpu-{i:03}\n Port 2200\n" for i in range(300)),
        encoding="utf-8",
    )
    limited = parse_ssh_config_hosts(config, max_candidates=3)
    assert limited["truncated"] and limited["truncated_reason"] == "max_candidates"
    assert [entry["alias"] for entry in limited["candidates"]] == ["gpu-000", "gpu-001", "gpu-002"]
    assert len(parse_ssh_config_hosts(config)["candidates"]) == 256
    matched = parse_ssh_config_hosts(config, max_rule_checks=50)
    assert matched["truncated"] and matched["truncated_reason"] == "max_rule_checks"
    assert [entry["alias"] for entry in matched["candidates"]] == ["gpu-000", "gpu-001"]
    assert all(entry["target_uncertain"] for entry in matched["candidates"])


def test_ssh_display_fields_validate_and_proxycommand_preempts_jump(tmp_path):
    config = tmp_path / "config"
    config.write_text(
        'Host blocked secret\n ProxyCommand none\n'
        'Host secret\n ProxyCommand private-command\n'
        'Host bad\n HostName "/private/my-secret"\n User "bad user"\n Port 65536\n ProxyJump exploit/path\n'
        'Host invalid\n HostName bad\\host\n User "bad\x00user"\n Port -2\n ProxyJump "jump\x1fhost"\n'
        'Host first\n ProxyJump user@[2001:db8::1]:2200,other-hop\n ProxyCommand another-command\n'
        'Host *\n ProxyJump bastion\n',
        encoding="utf-8",
    )
    result = parse_ssh_config_hosts(config)
    entries = {entry["alias"]: entry for entry in result["candidates"]}
    for alias in ("blocked", "secret"):
        assert "proxy_jump" not in entries[alias]
    for alias in ("bad", "invalid"):
        assert not {"hostname", "user", "port", "proxy_jump"} & entries[alias].keys()
        assert entries[alias]["target_uncertain"]
    assert entries["first"]["proxy_jump"] == "user@[2001:db8::1]:2200,other-hop"
    assert "private-command" not in str(result) and "another-command" not in str(result)


def test_ssh_discovery_normalizes_targets_skips_uncertain_bans_and_reports_invalid_utf8(api, monkeypatch):
    client, _, path = api
    config = path / "ssh" / "config"
    config.parent.mkdir()
    config.write_text(
        "Host known\n HostName [2001:0DB8:0:0:0:0:0:1]\n"
        "Host certain\n HostName 2001:db8::1\n Port 00022\n"
        "Host unresolved\n HostName %n\n"
        "Host scope\n HostName [fe80::1%%en0]\n"
        "Host local\n HostName %h.LAB.INTERNAL.\n"
        "Host same-estimate\n HostName unresolved\n"
        "Host other-port\n HostName [2001:db8::1]\n Port 65535\n",
        encoding="utf-8",
    )
    save_nodes(client, {"alias": "known", "banned": True}, {"alias": "unresolved", "banned": True})

    def unexpected_process(*args, **kwargs):
        pytest.fail("不确定的目标不得通过外部命令解析")

    monkeypatch.setattr(gpu_cluster_api.subprocess, "run", unexpected_process)
    url = API + "/ssh-config/discover"
    response = client.post(url, json={"consent": True})
    assert response.status_code == 200
    entries = {entry["alias"]: entry for entry in response.json()["candidates"]}
    assert entries["certain"]["hostname"] == "2001:db8::1"
    assert entries["certain"]["banned_match_alias"] == "known"
    assert entries["certain"]["target_uncertain"] is False
    assert entries["scope"]["hostname"] == "fe80::1%en0"
    assert entries["local"]["hostname"] == "local.lab.internal"
    assert entries["unresolved"]["saved_banned"] and entries["unresolved"]["target_uncertain"]
    assert "hostname" not in entries["unresolved"]
    for alias in ("same-estimate", "unresolved", "other-port"):
        assert not entries[alias]["matches_banned_target"]
        assert entries[alias]["target_uncertain"]
    (config.parent / "bad.conf").write_bytes(b"Host invalid-utf8\n HostName bad\xffhost\n")
    with config.open("a", encoding="utf-8") as stream:
        stream.write("Include bad.conf\n")
    payload = client.post(url, json={"consent": True}).json()
    assert payload["partial"] is True
    assert payload["target_uncertain"] is True
    assert all(entry["target_uncertain"] and not entry["matches_banned_target"] for entry in payload["candidates"])
    assert "invalid-utf8" not in {entry["alias"] for entry in payload["candidates"]}


def test_ssh_discovery_never_confirms_ban_from_truncated_candidates(api, monkeypatch):
    client, _, path = api
    config = path / "ssh" / "config"
    config.parent.mkdir()
    config.write_text("Host first known\n HostName shared.lab.test\n", encoding="utf-8")
    save_nodes(client, {"alias": "known", "banned": True})
    monkeypatch.setattr(gpu_cluster_api, "read_ssh_config",
                        lambda path: gpu_antiban.read_ssh_config(path, max_candidates=1))
    response = client.post(API + "/ssh-config/discover", json={"consent": True})
    assert response.status_code == 200
    result = response.json()
    assert result["truncated"] and result["truncated_reason"] == "max_candidates"
    assert result["target_uncertain"] is True
    entry, = result["candidates"]
    assert entry["alias"] == "first"
    assert entry["target_uncertain"] and not entry["matches_banned_target"]


def test_ssh_discovery_does_not_hold_node_lock_during_config_scan(api, monkeypatch):
    client, _, path = api
    config = path / "ssh" / "config"
    config.parent.mkdir()
    config.write_text("Host newly-saved\n", encoding="utf-8")
    scanning = Event()
    finish_scan = Event()
    original_read = gpu_cluster_api.read_ssh_config

    def slow_scan(cfg_path):
        scanning.set()
        assert finish_scan.wait(5)
        return original_read(cfg_path)

    monkeypatch.setattr(gpu_cluster_api, "read_ssh_config", slow_scan)
    with ThreadPoolExecutor(max_workers=2) as executor:
        discovery = executor.submit(client.post, API + "/ssh-config/discover", json={"consent": True})
        try:
            assert scanning.wait(3)
            write = executor.submit(save_nodes, client, {"alias": "newly-saved", "banned": True})
            assert write.result(timeout=3).status_code == 200
        finally:
            finish_scan.set()
        result = discovery.result(timeout=3)
    assert result.status_code == 200
    assert result.json()["candidates"][0]["saved_banned"] is True


def test_ssh_config_discovery_filters_git_preserves_bans_and_only_returns_display_fields(api, monkeypatch):
    client, calls, path = api
    save_nodes(client, {"alias": "ZJU-46", "banned": True, "ban_reason": "既有原因", "notes": "既有备注"},
               {"alias": "gpu46-alt"}, {"alias": "gitee", "banned": True})
    config = path / "ssh" / "config"
    config.parent.mkdir()
    config.write_text(
        'Host zju-46 ZJU-46\n HostName GPU46.LAB.TEST.\n Port 0022\n'
        'Host new-alt gpu46-alt\n HostName gpu46.lab.test\n Port 22\n'
        '  IdentityFile /private/id_ed25519\n  CertificateFile /private/id-cert.pub\n'
        '  ProxyCommand /private/proxy\n  SetEnv TOKEN=not-for-display\n'
        '  LocalForward 9999 tunnel:22\n  RemoteForward 9998 tunnel:22\n'
        '  User "lab\x1buser"\n  ProxyJump jump\n'
        'Host gpu46-other-port\n HostName gpu46.lab.test\n Port 2200\n'
        'Host GitHub.COM build-code\n HostName SSH.GITHUB.COM.\n'
        'Host gitlab\n HostName gitlab.lab.internal\n'
        'Host github.com.\n'
        'Host gitee same-gitee-target\n HostName gitee.com\n',
        encoding="utf-8",
    )
    real_open = os.open

    def read_only_expected(file, flags, *args, **kwargs):
        assert file in {config.parent, config, config.name}
        assert flags & os.O_ACCMODE == os.O_RDONLY
        return real_open(file, flags, *args, **kwargs)

    monkeypatch.setattr(gpu_antiban.os, "open", read_only_expected)
    url = API + "/ssh-config/discover"
    response = client.post(url, json={"consent": True})
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    payload = response.json()
    assert payload["source_summary"] == "~/.ssh/config"
    assert payload["filtered_git_count"] == 5
    for secret in (str(path), "IdentityFile", "CertificateFile", "ProxyCommand", "SetEnv", "LocalForward",
                   "RemoteForward", "/private/", "not-for-display", "既有原因", "既有备注"):
        assert secret not in response.text
    entries = {entry["alias"]: entry for entry in payload["candidates"]}
    assert list(entries) == ["zju-46", "new-alt", "gpu46-alt", "gpu46-other-port", "gitlab"]
    assert entries["new-alt"] == {
        "alias": "new-alt", "hostname": "gpu46.lab.test", "port": "22",
        "is_git_host": False, "already_saved": False, "saved_banned": False,
        "matches_banned_target": True, "banned_match_alias": "ZJU-46", "target_uncertain": False,
    }
    assert entries["zju-46"]["already_saved"] and entries["zju-46"]["saved_banned"]
    assert entries["gpu46-alt"]["already_saved"] and not entries["gpu46-alt"]["saved_banned"]
    assert entries["gpu46-alt"]["matches_banned_target"]
    assert not entries["gpu46-other-port"]["matches_banned_target"]
    unfiltered = client.post(url, json={"consent": True, "include_git_hosts": True}).json()
    assert unfiltered["filtered_git_count"] == 0
    git = {entry["alias"]: entry for entry in unfiltered["candidates"] if entry["is_git_host"]}
    assert set(git) == {"GitHub.COM", "build-code", "github.com.", "gitee", "same-gitee-target"}
    assert git["same-gitee-target"]["banned_match_alias"] == "gitee"
    assert calls == []


def test_ssh_config_discovery_default_never_runs_ssh_and_redacts_read_errors(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    config = tmp_path / ".ssh" / "config"
    config.parent.mkdir()
    config.write_text(
        'Host alias-1 alias-2\n HostName test.example\n'
        'Host gpu-special\n HostName 10.0.0.17\n'
        'Match all # 静态默认值\n Port 2200\n',
        encoding="utf-8",
    )

    def unexpected_process(*args, **kwargs):
        pytest.fail("发现路径不得运行 ssh -G 或发起 SSH 探测")

    monkeypatch.setattr("app.backend.gpu_cluster_api.subprocess.run", unexpected_process)
    app = FastAPI()
    register_gpu_cluster_routes(app)
    client = TestClient(app)
    save_nodes(client, {"alias": "alias-1", "banned": True}, {"alias": "10.0.0.17", "banned": True})
    url = API + "/ssh-config/discover"
    response = client.post(url, json={"consent": True})
    assert response.status_code == 200
    entries = {entry["alias"]: entry for entry in response.json()["candidates"]}
    assert entries["alias-2"]["banned_match_alias"] == "alias-1"
    assert entries["gpu-special"]["banned_match_alias"] == "10.0.0.17"
    assert entries["alias-2"]["port"] == "2200"
    with config.open("a", encoding="utf-8") as stream:
        stream.write('Match exec "unsafe command"\n HostName ignored\n')
    uncertain = client.post(url, json={"consent": True})
    assert uncertain.status_code == 200
    assert uncertain.json()["target_uncertain"] is True
    entries = uncertain.json()["candidates"]
    assert all(entry["target_uncertain"] and not entry["matches_banned_target"] for entry in entries)
    assert next(entry for entry in entries if entry["alias"] == "alias-1")["saved_banned"]
    real_open = os.open

    def unreadable(file, flags, *args, **kwargs):
        if file in {config.resolve(), config.name}:
            raise PermissionError(f"private path: {file}")
        return real_open(file, flags, *args, **kwargs)

    monkeypatch.setattr(gpu_antiban.os, "open", unreadable)
    response = client.post(url, json={"consent": True})
    assert response.status_code == 503
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {"detail": "无法读取本机 SSH 配置，请检查文件权限后重试。"}


def test_node_import_conditional_put_preserves_concurrent_node_changes(api):
    client, _, _ = api
    initial = save_nodes(client, {"alias": "existing"})
    latest = save_nodes(client, {"alias": "existing", "banned": True, "notes": "另一窗口更新"})
    new_node = {"alias": "new"}
    url = API + "/nodes"
    response = client.put(url, headers={"If-Match": initial.headers["etag"]},
                          json={"nodes": [*initial.json()["nodes"], new_node]})
    assert response.status_code == 412
    assert client.get(url).json() == latest.json()
    imported = client.put(url, headers={"If-Match": latest.headers["etag"]},
                          json={"nodes": [*latest.json()["nodes"], new_node]})
    assert imported.status_code == 200
    assert imported.json()["nodes"][0] == latest.json()["nodes"][0]
    assert imported.headers["etag"] == client.get(url).headers["etag"] != latest.headers["etag"]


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
    assert result["current_user"] is result["current_uid"] is None
    assert result["own_pids"] == result["own_gpu_uuids"] == result["own_fast_gpu_uuids"] == []
    assert result["unknown_owner_pids"] == [1313]
    assert result["owner_complete"] is False
    argv, options = calls[0]
    assert argv[:9] == ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=6",
                        "-o", "StrictHostKeyChecking=accept-new", "--", "zju-46"]
    assert len(argv) == 10
    assert "--query-gpu=index,uuid,name,memory.total,memory.used,memory.free,utilization.gpu,temperature.gpu" in argv[9]
    assert "--query-compute-apps=gpu_uuid,pid,process_name,used_memory" in argv[9]
    assert "__RA_GPU_PROC_OWNERS__" in argv[9]
    assert argv[9].startswith("sh -c '")
    assert "ps -eo pid=,euid= 2>/dev/null" in argv[9]
    assert options["shell"] is False and options["timeout"] == 12


def test_probe_returns_gpu_processes_owned_by_current_ssh_user(api):
    client, _, _ = api
    save_nodes(client, {"alias": "with-owners"})
    response = client.post(API + "/nodes/with-owners/probe")
    assert response.status_code == 200
    result = response.json()
    assert result["current_user"] == "long_ssh_account"
    assert result["current_uid"] == 1001
    assert result["own_pids"] == [1313, 2020]
    assert result["own_gpu_uuids"] == [uuid(0).lower(), uuid(1).lower()]
    assert result["own_fast_gpu_uuids"] == [uuid(0).lower()]
    assert [app["pid"] for app in result["apps"]] == [1313, 2020, 3030]
    assert result["owner_complete"] is True and result["unknown_owner_pids"] == []
    assert "pid_owners" not in result


def test_legacy_probe_without_compute_apps_has_complete_ownership(api):
    client, _, _ = api
    save_nodes(client, {"alias": "legacy-no-apps"})
    result = client.post(API + "/nodes/legacy-no-apps/probe").json()
    assert result["apps"] == result["unknown_owner_pids"] == []
    assert result["current_uid"] is None and result["owner_complete"] is True


@pytest.mark.parametrize("shell", ["/bin/sh", "/bin/tcsh"])
def test_probe_command_executes_via_login_shell_and_degrades_when_ps_fails(shell, tmp_path):
    if not Path(shell).is_file():
        pytest.skip(f"{shell} 不可用")
    scripts = {
        "nvidia-smi": f"""case "$1" in
            --query-gpu=*) printf '%s\\n' '0, {uuid(0)}, H100, 81920, 8128, 73792, 0, 42' ;;
            --query-compute-apps=*) printf '%s\\n' '{uuid(0)}, 41, python, 8128' '{uuid(0)}, 42, python, 900' ;;
            *) exit 4 ;;
        esac""",
        "id": """case "$1" in
            -un) printf '%s\\n' long_account_name_in_full ;;
            -u) printf '%s\\n' 1001 ;;
            *) exit 4 ;;
        esac""",
        "ps": """[ "$*" = '-eo pid=,euid=' ] && [ -z "$PROBE_PS_FAIL" ] || exit 4
            printf '%s\\n' ' 41 1001' ' 42 1002'""",
    }
    for name, script in scripts.items():
        path = tmp_path / name
        path.write_text(f"#!/bin/sh\n{script}\n", encoding="utf-8")
        path.chmod(0o700)
    args = [shell, *(["-f"] if shell.endswith("tcsh") else []), "-c", gpu_cluster_api._PROBE_COMMAND]
    env = {**os.environ, "PATH": f"{tmp_path}:/usr/bin:/bin"}
    for ps_fails in ("", "1"):
        result = subprocess.run(args, env={**env, "PROBE_PS_FAIL": ps_fails}, check=True,
                                capture_output=True, text=True, timeout=5)
        data = gpu_cluster_api._parse_probe_output("sandbox", result.stdout)
        assert (data["current_user"], data["current_uid"]) == ("long_account_name_in_full", 1001)
        assert data["own_pids"] == ([] if ps_fails else [41])
        assert data["unknown_owner_pids"] == ([41, 42] if ps_fails else [])
        assert data["owner_complete"] is (not ps_fails)


def test_cluster_overview_banned_targets_and_unregistered_aliases_never_run_ssh(api):
    client, calls, _ = api
    save_nodes(client, {"alias": "zju-46", "banned": True}, {"alias": "gpu46-alt"})
    response = client.post(API + "/cluster-overview", json={
        "aliases": ["not-saved", "ZJU-46", "zju-46", "gpu46-alt", "gpu46.lab.test", "not-saved"],
    })
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    result = response.json()
    assert [(item["node_alias"], item["status"]) for item in result["nodes"]] == [
        ("not-saved", "unregistered"), ("ZJU-46", "banned"), ("gpu46-alt", "banned"), ("gpu46.lab.test", "banned"),
    ]
    assert result["nodes"][0]["error"] == "节点未在本地配置中登记。"
    assert all("严禁 SSH 探测或绕过" in item["error"] for item in result["nodes"][1:])
    assert result["summary"]["banned_nodes"] == 3 and result["summary"]["failed_nodes"] == 1
    assert result["summary"]["probed_nodes"] == 0
    assert calls == []


def test_cluster_overview_validates_local_strict_request_before_ssh(api):
    client, calls, _ = api
    save_nodes(client, {"alias": "saved"})
    denied = client.post(API + "/cluster-overview", json={"aliases": ["saved"]},
                         headers={"Origin": "https://example.invalid"})
    assert denied.status_code == 403
    assert denied.headers["cache-control"] == "no-store"
    invalid_bodies = [
        {"aliases": []}, {"aliases": ["saved"] * 33}, {"aliases": "saved"},
        {"aliases": ["-unsafe"]}, {"aliases": ["saved"], "command": "topsecret"},
        *({"aliases": ["saved"], "my_pids_by_alias": {"saved": [pid]}} for pid in ("1", 0, True)),
        {"aliases": ["saved"], "my_pids_by_alias": {"saved": [1] * 257}},
    ]
    for body in invalid_bodies:
        response = client.post(API + "/cluster-overview", json=body)
        assert response.status_code == 422
        assert response.headers["cache-control"] == "no-store"
        assert "topsecret" not in response.text
    assert calls == []


def test_cluster_overview_rechecks_registration_and_ban_after_batch_validation(api, monkeypatch):
    client, calls, _ = api
    save_nodes(client, {"alias": "zju-46"}, {"alias": "gpu46-alt"}, {"alias": "removed"}, {"alias": "safe"})
    original_lock = gpu_cluster_api._config_lock
    first_read = True

    @contextmanager
    def lock_with_concurrent_update(*, write=False):
        nonlocal first_read
        update_after_read = first_read and not write
        if update_after_read:
            first_read = False
        with original_lock(write=write) as path:
            yield path
        if update_after_read:
            with original_lock(write=True) as path:
                gpu_cluster_api.atomic_json_write(path, {"nodes": [
                    {"alias": "zju-46", "banned": True}, {"alias": "gpu46-alt"}, {"alias": "safe"},
                ]})

    monkeypatch.setattr(gpu_cluster_api, "_config_lock", lock_with_concurrent_update)
    response = client.post(API + "/cluster-overview", json={"aliases": ["gpu46-alt", "removed", "safe"]})
    assert response.status_code == 200
    assert [item["status"] for item in response.json()["nodes"]] == ["banned", "unregistered", "ok"]
    assert response.json()["summary"]["all_registered_nodes_probed"] is False
    assert [argv[8] for argv, _ in calls] == ["safe"]


def test_cluster_overview_resolves_each_alias_once_across_checks_and_workers(monkeypatch, tmp_path):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    aliases = [f"gpu-{index}" for index in range(6)]
    locked = ["locked-first", "locked-last"]
    resolved = Counter()
    queried = []

    def resolver(alias):
        resolved[alias] += 1
        return f"{alias}.lab.test", 22

    def runner(argv, **kwargs):
        queried.append(argv[8])
        return subprocess.CompletedProcess(argv, 0, "No devices were found\n__RA_GPU_COMPUTE_APPS__\n", "")

    app = FastAPI()
    register_gpu_cluster_routes(app, ssh_runner=runner, ssh_target_resolver=resolver)
    client = TestClient(app)
    save_nodes(client, *({"alias": alias, "banned": alias in locked} for alias in aliases + locked))
    partial = client.post(API + "/cluster-overview", json={"aliases": aliases[:-1]}).json()
    assert partial["summary"]["all_registered_nodes_probed"] is False
    resolved.clear()
    queried.clear()
    complete = client.post(API + "/cluster-overview", json={"aliases": aliases + ["GPU-0"]}).json()
    assert complete["summary"]["all_registered_nodes_probed"] is True
    assert complete["summary"]["owner_complete"] is True
    assert resolved == Counter(aliases + locked)
    assert Counter(queried) == Counter(aliases)


def test_cluster_overview_disconnect_stops_queued_ssh(monkeypatch, tmp_path):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    aliases = [f"gpu-{index}" for index in range(7)]
    started = Event()
    release = Event()
    barrier = Barrier(4, action=started.set, timeout=5)
    queried = []

    def runner(argv, **kwargs):
        queried.append(argv[8])
        if argv[8] in aliases[:4]:
            barrier.wait()
            assert release.wait(5)
        return subprocess.CompletedProcess(argv, 0, "No devices were found\n__RA_GPU_COMPUTE_APPS__\n", "")

    app = FastAPI()
    register_gpu_cluster_routes(app, ssh_runner=runner)
    save_nodes(TestClient(app), *({"alias": alias} for alias in aliases))

    async def disconnect():
        disconnect_now = asyncio.Event()
        cancellation_observed = asyncio.Event()
        loop = asyncio.get_running_loop()

        class ObservedEvent(Event):
            def set(self):
                super().set()
                loop.call_soon_threadsafe(cancellation_observed.set)

        monkeypatch.setattr(gpu_cluster_api, "Event", ObservedEvent)
        sent_body = False
        path = API + "/cluster-overview"

        async def receive():
            nonlocal sent_body
            if not sent_body:
                sent_body = True
                return {"type": "http.request", "body": json.dumps({"aliases": aliases}).encode(), "more_body": False}
            await disconnect_now.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            pass

        scope = {"type": "http", "asgi": {"version": "3.0", "spec_version": "2.4"}, "http_version": "1.1",
                 "method": "POST", "scheme": "http", "path": path, "query_string": b"", "root_path": "",
                 "client": ("127.0.0.1", 12345), "server": ("localhost", 80),
                 "headers": [(b"host", b"localhost"), (b"content-type", b"application/json")]}
        task = asyncio.create_task(app(scope, receive, send))
        try:
            assert await asyncio.to_thread(started.wait, 4)
            assert Counter(queried) == Counter(aliases[:4])
            disconnect_now.set()
            await asyncio.wait_for(cancellation_observed.wait(), 4)
        finally:
            release.set()
            await asyncio.wait_for(task, 5)
        assert Counter(queried) == Counter(aliases[:4])

    asyncio.run(disconnect())


def test_cluster_overview_runs_four_ssh_queries_concurrently_and_keeps_partial_results(monkeypatch, tmp_path):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    started = Barrier(4, timeout=5)
    aliases = ["second", "broken", "first", "timeout"]

    def runner(argv, **kwargs):
        alias = argv[8]
        assert kwargs["timeout"] == 12
        started.wait()
        if alias == "timeout":
            raise subprocess.TimeoutExpired(argv, kwargs["timeout"], stderr="topsecret")
        if alias == "broken":
            return subprocess.CompletedProcess(argv, 1, "topsecret", "Permission denied: topsecret")
        index = 0 if alias == "first" else 1
        output = (f"0, {uuid(index)}, H100, 81920, 8128, 73792, 0, 42\n"
                  f"\n__RA_GPU_COMPUTE_APPS__\n{uuid(index)}, 41, python, 8128\n"
                  "\n__RA_GPU_PROC_OWNERS__\n__USER__=me\n__UID__=1001\n"
                  f"41 {1001 if alias == 'first' else 1002}\n")
        return subprocess.CompletedProcess(argv, 0, output, "")

    app = FastAPI()
    register_gpu_cluster_routes(app, ssh_runner=runner)
    client = TestClient(app)
    save_nodes(client, *({"alias": alias} for alias in aliases))
    response = client.post(API + "/cluster-overview", json={
        "aliases": aliases + ["second"], "my_pids_by_alias": {"SECOND": [41]},
    })
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert "topsecret" not in response.text
    result = response.json()
    assert result["status"] == "ok"
    assert [item["node_alias"] for item in result["nodes"]] == aliases
    assert [item["status"] for item in result["nodes"]] == ["ok", "failed", "ok", "failed"]
    assert result["nodes"][1]["error"] == "SSH 认证失败，请检查本机 SSH 配置与权限。"
    assert result["nodes"][3]["error"] == "SSH 查询超时，请稍后重试。"
    assert result["nodes"][0]["own_pids"] == result["nodes"][2]["own_pids"] == [41]
    assert result["summary"]["own_fast_gpus_total"] == 2
    assert result["summary"]["owner_complete"] is True
    assert result["summary"]["all_registered_nodes_probed"] is False
    assert result["summary"]["other_nodes_fast_count_by_alias"] == {"first": 1, "second": 1}
    assert [alert["node_alias"] for alert in result["summary"]["zero_util_alerts"]] == ["second", "first"]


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


def test_default_target_resolver_normalizes_local_config_and_rejects_timeouts(monkeypatch, tmp_path):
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
    save_nodes(client, {"alias": "zju-46", "banned": True}, {"alias": "gpu46.lab.test"}, {"alias": "alt"})
    assert client.post(API + "/nodes/ZJU-46/probe").status_code == 403
    assert config_calls == []
    assert client.post(API + "/nodes/gpu46.lab.test/probe").status_code == 503
    assert config_calls == ["gpu46.lab.test"]
    assert client.post(API + "/nodes/alt/probe").status_code == 403
    assert config_calls == ["gpu46.lab.test", "alt", "zju-46"]


@pytest.mark.parametrize("unverified_alias", ["requested", "locked"])
@pytest.mark.parametrize("failure", ["error", "timeout", "invalid"])
def test_all_ssh_paths_fail_closed_with_unverified_target_and_bans(monkeypatch, tmp_path, unverified_alias, failure):
    monkeypatch.setenv("ASSISTANT_DATA_DIR", str(tmp_path))
    requested = []
    resolved = []

    def resolver(alias):
        resolved.append(alias)
        if alias != unverified_alias:
            return f"{alias}.lab.test", 22
        if failure == "error":
            raise RuntimeError("topsecret")
        if failure == "timeout":
            raise subprocess.TimeoutExpired(alias, 2, stderr="topsecret")
        return "topsecret host", 65536

    def runner(argv, **kwargs):
        requested.append(argv[8])
        return subprocess.CompletedProcess(argv, 0, "No devices were found\n__RA_GPU_COMPUTE_APPS__\n", "")

    app = FastAPI()
    register_gpu_cluster_routes(app, ssh_runner=runner, ssh_target_resolver=resolver)
    client = TestClient(app)
    save_nodes(client, {"alias": "requested"}, {"alias": "locked", "banned": True})
    diagnostic = "存在封禁节点且无法核实目标主机的 SSH 配置，已拒绝发起连接。"
    for response in (client.post(API + "/nodes/requested/probe"), remote_log(client, "requested")):
        assert response.status_code == 503
        assert response.headers["cache-control"] == "no-store"
        assert response.json() == {"detail": diagnostic}
    overview = client.post(API + "/cluster-overview", json={"aliases": ["requested"]})
    assert overview.status_code == 200
    assert overview.json()["nodes"] == [{"node_alias": "requested", "status": "unverified", "error": diagnostic}]
    assert overview.json()["summary"]["all_registered_nodes_probed"] is False
    assert requested == []

    save_nodes(client, {"alias": "requested"})
    resolved.clear()
    assert client.post(API + "/nodes/requested/probe").status_code == 200
    assert remote_log(client, "requested").status_code == 200
    assert client.post(API + "/cluster-overview", json={"aliases": ["requested"]}).json()["nodes"][0]["status"] == "ok"
    assert requested == ["requested"] * 3 and resolved == []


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
