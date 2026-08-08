"""Regression coverage for nexrade_req gateway errors in SDK predicates."""

from __future__ import annotations

import importlib
import inspect

import pytest

from nexrade.sdk.base import Base
from nexrade.sdk.delivery.nexrade import _REGISTRY as DELIVERY_REGISTRY
from nexrade.sdk.future.nexrade import _REGISTRY as FUTURE_REGISTRY
from nexrade.sdk.spot.nexrade import _PROVIDERS, _REGISTRY as SPOT_REGISTRY


GATEWAY_ERRORS = (
    {"error": "timeout"},
    {"error": "all proxy attempts failed"},
    {"error": "upstream response body could not be read"},
    {"error": "upstream response body exceeded limits"},
)


def _sdk_classes():
    registries = (SPOT_REGISTRY, _PROVIDERS, FUTURE_REGISTRY, DELIVERY_REGISTRY)
    classes = []
    for registry in registries:
        for module_path, class_name in registry.values():
            sdk_class = getattr(importlib.import_module(module_path), class_name)
            if issubclass(sdk_class, Base) and "is_success" in sdk_class.__dict__:
                classes.append(sdk_class)
    return classes


SDK_CLASSES = _sdk_classes()


class _PermissiveSdk(Base):
    def is_success(self, response):
        return True


@pytest.mark.parametrize("response", GATEWAY_ERRORS)
def test_base_guard_rejects_nexrade_req_gateway_errors(response) -> None:
    assert _PermissiveSdk().is_success(response) is False


def test_base_guard_delegates_non_gateway_responses() -> None:
    assert _PermissiveSdk().is_success({"result": True}) is True


@pytest.mark.parametrize("sdk_class", SDK_CLASSES, ids=lambda cls: cls.__name__)
@pytest.mark.parametrize("response", GATEWAY_ERRORS)
def test_all_sdk_predicates_reject_nexrade_req_gateway_errors(sdk_class, response) -> None:
    sdk = object.__new__(sdk_class)
    assert sdk.is_success(response) is False


def test_all_registered_sdk_predicates_are_covered() -> None:
    expected = {
        class_name
        for registry in (SPOT_REGISTRY, _PROVIDERS, FUTURE_REGISTRY, DELIVERY_REGISTRY)
        for _, class_name in registry.values()
    }
    assert {sdk_class.__name__ for sdk_class in SDK_CLASSES} == expected


def test_kraken_empty_error_envelope_remains_successful() -> None:
    from nexrade.sdk.spot.kraken import KrakenSpotSdk

    sdk = object.__new__(KrakenSpotSdk)
    assert sdk.is_success({"error": [], "result": {"XXBTZUSD": {}}}) is True


def test_phemex_null_error_envelope_remains_successful() -> None:
    from nexrade.sdk.spot.phemex import PhemexSpotSdk

    sdk = object.__new__(PhemexSpotSdk)
    assert sdk.is_success({"error": None, "result": {}}) is True
