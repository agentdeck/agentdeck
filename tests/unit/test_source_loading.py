"""Fresh authored imports preserve aliases and changing filesystem boundaries."""

import sys
from types import ModuleType

import pytest

from agentdeck.core._source_loading import authored_source


def _link(path, target, *, directory=False):
    try:
        path.symlink_to(target, target_is_directory=directory)
    except OSError as exc:
        pytest.skip(f"This host cannot create symlinks: {exc}")


@pytest.mark.parametrize("file_link", [False, True])
def test_scope_restores_module_reaching_authored_source_through_alias(
    tmp_path, monkeypatch, file_link
):
    root = tmp_path / "authored"
    root.mkdir()
    source = root / "helper.py"
    source.write_text("VALUE = 3\n", encoding="utf-8")
    alias = tmp_path / "alias"
    if file_link:
        _link(alias, source)
        module_path = alias
    else:
        _link(alias, root, directory=True)
        module_path = alias / "helper.py"
    module = ModuleType("unrelated_cached_name")
    module.__file__ = str(module_path)
    monkeypatch.setitem(sys.modules, module.__name__, module)
    with authored_source(root):
        assert module.__name__ not in sys.modules
    assert sys.modules[module.__name__] is module


def test_cleanup_rechecks_a_directory_alias_changed_during_invocation(tmp_path, monkeypatch):
    root = tmp_path / "authored"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    for parent in (root, outside):
        (parent / "helper.py").write_text("VALUE = 3\n", encoding="utf-8")
    alias = tmp_path / "alias"
    _link(alias, outside, directory=True)
    name = "module_with_nonlocal_name"
    module = ModuleType(name)
    module.__file__ = str(alias / "helper.py")
    monkeypatch.setitem(sys.modules, name, module)
    with authored_source(root):
        assert sys.modules[name] is module
        alias.unlink()
        _link(alias, root, directory=True)
    assert name not in sys.modules


def test_authored_directory_does_not_claim_file_symlink_to_foreign_module(tmp_path, monkeypatch):
    root = tmp_path / "authored"
    root.mkdir()
    foreign = tmp_path / "foreign.py"
    foreign.write_text("VALUE = 9\n", encoding="utf-8")
    alias = root / "helper.py"
    _link(alias, foreign)
    name = "foreign_module_alias"
    module = ModuleType(name)
    module.__file__ = str(alias)
    monkeypatch.setitem(sys.modules, name, module)
    with authored_source(root):
        assert sys.modules[name] is module
    assert sys.modules[name] is module
