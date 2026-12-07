"""Renderer metadata must be safe before a Player response can be acquired."""

import copy
import json
from types import MappingProxyType

import pytest

from agentdeck import RenderResult


@pytest.mark.parametrize("metadata", [[], "metadata", 1, MappingProxyType({})])
def test_metadata_requires_a_dict(metadata):
    with pytest.raises(TypeError, match="RenderResult.metadata must be a JSON-serializable dict"):
        RenderResult("view", metadata=metadata)


@pytest.mark.parametrize("value", [{"set"}, object(), b"bytes", complex(1, 2)])
def test_metadata_rejects_non_json_values(value):
    with pytest.raises(TypeError):
        RenderResult("view", metadata={"nested": [value]})


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_metadata_rejects_non_finite_numbers(value):
    with pytest.raises(ValueError):
        RenderResult("view", metadata={"nested": [value]})


def test_metadata_rejects_cycles():
    metadata = {"nested": []}
    metadata["nested"].append(metadata)
    with pytest.raises(ValueError, match="Circular reference"):
        RenderResult("view", metadata=metadata)


def test_metadata_normalises_none_and_json_containers():
    assert RenderResult("view", metadata=None).metadata == {}
    result = RenderResult("view", metadata={1: ("section", {"enabled": True})})
    assert result.metadata == {"1": ["section", {"enabled": True}]}
    assert json.loads(json.dumps(result.metadata, allow_nan=False)) == result.metadata


def test_metadata_is_a_deeply_immutable_independent_snapshot():
    metadata = {"sections": [{"name": "health", "values": [10]}]}
    result = RenderResult("view", metadata=metadata)
    metadata["sections"][0]["values"].append(20)
    metadata["sections"].clear()
    assert result.metadata == {"sections": [{"name": "health", "values": [10]}]}
    assert copy.deepcopy(result.metadata) == result.metadata
    with pytest.raises(TypeError):
        result.metadata["extra"] = True
    with pytest.raises(TypeError):
        result.metadata["sections"].append({})
    with pytest.raises(TypeError):
        result.metadata["sections"][0]["name"] = "changed"
    with pytest.raises(TypeError):
        result.metadata["sections"][0]["values"].clear()
