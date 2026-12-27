"""Workstation checks of the passive Antigravity capability probe."""
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from agy_remote_probe import remote_control_in_list  # noqa: E402


def update(**fields):
    return {"kind": "update", "msg": {"params": {"update": fields}}}


class CommandListTest(unittest.TestCase):
    def test_remote_control_must_be_an_advertised_name(self):
        for name in ("remote-control", "/remote-control"):
            with self.subTest(name=name):
                self.assertIs(remote_control_in_list(update(sessionUpdate="available_commands_update",
                                                           availableCommands=[{"name": name}])), True)
        self.assertIs(remote_control_in_list(update(sessionUpdate="available_commands_update", availableCommands=[
            {"name": "help", "description": "Help for /remote-control"}, {"name": "remote-controller"},
        ])), False)

    def test_empty_list_differs_from_no_list(self):
        self.assertIs(remote_control_in_list(update(sessionUpdate="available_commands_update", availableCommands=[])), False)
        self.assertIsNone(remote_control_in_list(update(sessionUpdate="available_commands_update")))
        self.assertIsNone(remote_control_in_list(update(sessionUpdate="agent_message_chunk",
                                                       content={"type": "text", "text": "/remote-control"})))
