"""Unit tests for pricing utilities and packaged pricing data."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from agentdeck.utils import pricing


@pytest.fixture(autouse=True)
def reset_pricing_cache():
    """Keep tests isolated from the global pricing cache."""
    pricing.reload_pricing()
    yield
    pricing.reload_pricing()


def test_load_pricing_data_reads_packaged_yaml():
    """The packaged pricing snapshot should expose providers and metadata."""
    data = pricing.load_pricing_data()

    assert "metadata" in data
    assert "openai" in data
    assert "anthropic" in data
    assert "google" in data
    assert "sources" in data["metadata"]


def test_validate_pricing_structure_rejects_non_mapping_root():
    """Validation should fail loudly before iterating malformed roots."""
    with pytest.raises(ValueError, match="pricing.yaml root must be a dict"):
        pricing._validate_pricing_structure([])  # type: ignore[arg-type]


def test_validate_pricing_structure_rejects_non_mapping_provider():
    """SPEC-PRICING V4: providers must map model names to pricing dicts."""
    with pytest.raises(ValueError, match="Invalid pricing for provider 'openai'"):
        pricing._validate_pricing_structure({"openai": "not-a-dict"})


def test_validate_pricing_structure_rejects_missing_required_cost_fields():
    """SPEC-PRICING V1: model entries need both input and output cost fields."""
    with pytest.raises(ValueError, match="input_cost_per_million"):
        pricing._validate_pricing_structure(
            {
                "openai": {
                    "gpt-test": {
                        "output_cost_per_million": 1.0,
                    }
                }
            }
        )


def test_validate_pricing_structure_rejects_non_numeric_costs():
    """SPEC-PRICING V2: cost fields must be numeric."""
    with pytest.raises(ValueError, match="expected number"):
        pricing._validate_pricing_structure(
            {
                "openai": {
                    "gpt-test": {
                        "input_cost_per_million": "0.1",
                        "output_cost_per_million": 1.0,
                    }
                }
            }
        )


def test_validate_pricing_structure_rejects_negative_costs():
    """SPEC-PRICING V3: negative cost values are invalid."""
    with pytest.raises(ValueError, match="Negative cost"):
        pricing._validate_pricing_structure(
            {
                "openai": {
                    "gpt-test": {
                        "input_cost_per_million": -1.0,
                        "output_cost_per_million": 1.0,
                    }
                }
            }
        )


def test_pyproject_packages_pricing_yaml():
    """SPEC-PRICING §5.2: pyproject must include config/*.yaml as package data."""
    pyproject = Path(__file__).resolve().parents[2] / "pyproject.toml"
    content = pyproject.read_text(encoding="utf-8")

    assert "[tool.setuptools.package-data]" in content
    assert '"config/*.yaml"' in content


def test_get_model_pricing_uses_provider_default():
    """Unknown models should fall back to provider _default when present."""
    data = pricing.load_pricing_data()
    expected = data["openai"]["_default"]
    input_cost, output_cost = pricing.get_model_pricing("openai", "nonexistent-openai-model")

    assert input_cost == expected["input_cost_per_million"]
    assert output_cost == expected["output_cost_per_million"]


def test_gpt41_mini_snapshot_retains_explicit_model_tariff():
    """A dated Mini identity must not silently use the larger provider default."""
    model = "gpt-4.1-mini-2025-04-14"
    assert pricing.get_model_pricing("openai", model) == (0.4, 1.6)
    cost, basis = pricing._estimate_cost("openai", model, 1000, 100)
    assert cost == pytest.approx(0.00056)
    assert basis["rate_source"] == "model"
    assert basis["tariff_model"] == model


@pytest.mark.parametrize(
    ("model", "expected"),
    [
        ("claude-sonnet-5", (2.0, 10.0)),
        ("claude-opus-5", (5.0, 25.0)),
    ],
)
def test_current_claude_5_models_have_explicit_pricing(model, expected):
    """Current Claude IDs must never settle through missing-pricing fallback."""
    assert pricing.get_model_pricing("anthropic", model) == expected


@pytest.mark.parametrize(
    ("provider", "model", "expected"),
    [
        ("openai", "gpt-6-luna", (0.10, 0.50)),
        ("openai", "gpt-6-astra", (10.0, 50.0)),
        ("openai", "gpt-6.1-sol", (2.0, 10.0)),
        ("openai", "gpt-6.1-terra", (1.0, 5.0)),
        ("openai", "chat-latest", (5.0, 30.0)),
        ("openai", "gpt-5.3-codex", (1.75, 14.0)),
        ("openai", "gpt-4o-mini-2024-07-18", (0.15, 0.60)),
        ("anthropic", "claude-fable-5-1", (10.0, 50.0)),
        ("anthropic", "claude-opus-5-5", (4.0, 20.0)),
        ("anthropic", "claude-sonnet-5-5", (2.0, 10.0)),
        ("anthropic", "claude-haiku-5-5", (0.10, 0.50)),
        ("anthropic", "claude-opus-4-6", (5.0, 25.0)),
        ("anthropic", "claude-sonnet-4-6", (3.0, 15.0)),
        ("anthropic", "claude-haiku-4-5", (1.0, 5.0)),
        ("anthropic", "claude-opus-4-1-20250805", (15.0, 75.0)),
        ("google", "gemini-4-argon", (2.0, 10.0)),
        ("google", "gemini-4-argon-cyber-permissive", (4.0, 20.0)),
        ("google", "gemini-3.8-flash-cyber", (1.5, 7.5)),
        ("google", "gemini-3.8-flash", (0.75, 3.75)),
        ("google", "gemini-3.5-flash", (1.50, 9.0)),
        ("google", "gemini-3.5-flash-lite", (0.30, 2.50)),
        ("google", "gemini-3.1-pro-preview", (2.0, 12.0)),
        ("google", "gemini-2.5-flash-lite", (0.10, 0.40)),
        ("google", "gemini-2.0-flash", (0.15, 0.60)),
    ],
)
def test_catalogued_api_ids_do_not_use_provider_fallback(provider, model, expected, monkeypatch):
    """A fallback can look plausible, especially when it equals a known rate."""
    provider_data = pricing.load_pricing_data()[provider]
    monkeypatch.setitem(
        provider_data,
        "_default",
        {"input_cost_per_million": 999.0, "output_cost_per_million": 999.0},
    )

    assert pricing.get_model_pricing(provider, model) == expected


def test_luna_base_cost_uses_its_tariff_instead_of_generic_openai_pricing():
    """A small uncached text workload must not inherit the $2/$8 fallback."""
    assert pricing.calculate_cost("openai", "gpt-6-luna", 10_000, 500) == pytest.approx(0.00125)


def test_gemini_20_flash_cost_uses_vertex_tariff():
    """GeminiPlayer bills through Vertex, whose rate differs from Developer API."""
    cost, basis = pricing._estimate_cost("google", "gemini-2.0-flash", 10_000, 500)

    assert cost == pytest.approx(0.0018)
    assert basis["rate_source"] == "model"
    assert basis["tariff_model"] == "gemini-2.0-flash"


def test_calculate_cost_returns_zero_and_warns_for_unknown_provider(caplog):
    """calculate_cost should preserve the zero-cost fallback on missing pricing."""
    with caplog.at_level(logging.WARNING):
        cost = pricing.calculate_cost("missing-provider", "missing-model", 1000, 500)

    assert cost == 0.0
    assert "Returning $0.00" in caplog.text


def test_load_pricing_data_returns_empty_dict_when_file_missing(monkeypatch):
    """Missing pricing.yaml should not crash callers."""
    pricing._pricing_data = None
    monkeypatch.setattr(pricing.Path, "exists", lambda self: False)

    data = pricing.load_pricing_data()

    assert data == {}
