"""The command lines: every verb that takes the lock exists, and every verb parses."""

import argparse

from col4a1a2 import cli
from col4a1a2.dev import labels as dev_labels
from col4a1a2.dev import subagents as dev_subagents


def _verbs(ap: argparse.ArgumentParser) -> dict[str, argparse.ArgumentParser]:
    """{"noun verb" or "verb": its parser}, walking one or two levels of subcommands."""
    out = {}
    for act in ap._actions:
        if isinstance(act, argparse._SubParsersAction):
            for name, sub in act.choices.items():
                inner = _verbs(sub)
                out.update({f"{name} {v}": p for v, p in inner.items()} if inner else {name: sub})
    return out


def test_every_writing_verb_is_a_real_command():
    assert cli.WRITING_VERBS <= set(_verbs(cli.build_parser()))
    assert dev_labels.WRITING <= set(_verbs(dev_labels.parser()))
    assert dev_subagents.WRITING <= set(_verbs(dev_subagents.parser()))


def test_each_command_parses_and_names_itself(monkeypatch):
    ap = cli.build_parser()
    cmds = _verbs(ap)
    assert {"papers fetch", "extractions run", "challenges run", "release build", "status", "check"} <= set(cmds)
    for cmd in cmds:
        a = ap.parse_args(cmd.split())
        assert a.cmd == cmd and callable(a.func), cmd


def test_main_dispatches_a_noun_verb_pair(monkeypatch, tmp_path):
    seen = []
    monkeypatch.setattr(cli, "cmd_status", lambda a: seen.append(a.cmd) or 0)
    ap = cli.build_parser()  # the parser binds the function when built, so rebuild after patching
    monkeypatch.setattr(cli, "build_parser", lambda: ap)
    assert cli.main(["status"]) == 0 and seen == ["status"]
