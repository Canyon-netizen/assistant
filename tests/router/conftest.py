"""路由器测试共用的流程夹具。"""
import time
from contextlib import closing

import pytest

from router import state
from router.config import load_config
from tests.router.test_flows import FlowCase, approve_rules, write_config


@pytest.fixture
def flow_case(tmp_path):
    config_path = write_config(tmp_path)
    config = load_config(config_path)
    state.connect_router_state(config["db"]).close()
    with closing(state.open_router_state(config["db"])) as conn:
        approve_rules(conn)
        case = FlowCase(conn, config)
        try:
            yield case
        finally:
            for run in state.running_runs(conn):
                case.executor.cancel(run.run_id)
            deadline = time.monotonic() + 10
            while state.running_runs(conn) and time.monotonic() < deadline:
                time.sleep(0.02)
