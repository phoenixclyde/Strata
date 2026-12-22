"""--log (P1302/C94): a test gate that runs a copy of the production config must not append to the production
engine log.  server.py hands cfg.get("log") to StrataEngine as the engine's stderr; --log overrides it without
editing the config file, so a config copy can stay byte-identical to production."""
import os
import subprocess
import sys
import unittest

from serve.server import apply_engine_log_override


class EngineLogOverride(unittest.TestCase):
    def test_override_replaces_the_config_log(self):
        cfg = {"log": "/data/strata-qwen38flash-udq4kxl-v2.log", "exe": "/data/bin/strata", "args": ["--serve"]}
        out = apply_engine_log_override(cfg, "/data/w1449/out/armB/engine.log")
        self.assertIs(out, cfg)
        self.assertEqual(cfg["log"], "/data/w1449/out/armB/engine.log")
        self.assertEqual(cfg["exe"], "/data/bin/strata")        # nothing else changes
        self.assertEqual(cfg["args"], ["--serve"])

    def test_no_log_keeps_the_config_value(self):
        cfg = {"log": "/data/strata-qwen38flash-udq4kxl-v2.log"}
        apply_engine_log_override(cfg, None)
        self.assertEqual(cfg["log"], "/data/strata-qwen38flash-udq4kxl-v2.log")

    def test_log_adds_the_key_when_the_config_has_none(self):
        cfg = {}
        apply_engine_log_override(cfg, "/tmp/engine.log")
        self.assertEqual(cfg, {"log": "/tmp/engine.log"})

    def test_cli_has_the_flag(self):
        here = os.path.dirname(os.path.abspath(__file__))
        root = os.path.dirname(here)
        r = subprocess.run([sys.executable, os.path.join(here, "server.py"), "--help"],
                           cwd=root, capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr[-400:])
        self.assertIn("--log PATH", r.stdout)
