"""Tests for scripts/gui_node.py -- compute-node GUI launcher helpers."""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

from gui_node import LOCAL_REFUSAL, format_tunnel_recipe, gui_on_node, local_run_refused


def test_gui_on_node_truth_table():
    assert gui_on_node({}) is False
    assert gui_on_node({"PRISM_GUI_ON_NODE": "0"}) is False
    assert gui_on_node({"PRISM_GUI_ON_NODE": ""}) is False
    assert gui_on_node({"PRISM_GUI_ON_NODE": "  "}) is False
    assert gui_on_node({"PRISM_GUI_ON_NODE": "1"}) is True


def test_local_run_refused_blocks_local_but_not_dry_run():
    env = {"PRISM_GUI_ON_NODE": "1"}
    assert local_run_refused([], env) == LOCAL_REFUSAL
    assert local_run_refused(["--dry-run"], env) is None
    assert local_run_refused([], {}) is None


def test_recipe_contains_three_parts_verbatim():
    out = format_tunnel_recipe("it010131.cluster.example", 5003, "abc", "login.example")
    assert "ssh -L 5003:it010131.cluster.example:5003 login.example" in out
    assert "it010131.cluster.example:5003" in out
    assert "http://localhost:5003/?token=abc" in out
