"""验证 chat_send_during_stream 配置校验与默认行为。"""

import pytest

from app.backend import config as cfg


def test_general_settings_default_send_during_stream_is_queue():
    defaults = cfg.default_config()
    assert defaults.general.chat_send_during_stream == "queue"


def test_apply_flat_updates_validates_send_during_stream(monkeypatch):
    monkeypatch.setattr(cfg, "save_config", lambda _candidate: True)
    original = cfg.config.general.chat_send_during_stream
    try:
        applied = cfg.apply_flat_updates({"chat_send_during_stream": "STEER"})
        assert applied == 1
        assert cfg.config.general.chat_send_during_stream == "steer"

        with pytest.raises(ValueError, match="queue 或 steer"):
            cfg.apply_flat_updates({"chat_send_during_stream": "invalid_mode"})
    finally:
        cfg.config.general.chat_send_during_stream = original
