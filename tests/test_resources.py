"""Flat typed declarations without authentication, publication, or host activity."""

from __future__ import annotations

import dataclasses
import inspect
import typing

import pydantic
import pytest

import worldcompute
from worldcompute import Cell, Mode, YAM, resources


def test_default_cell_selects_the_existing_single_yam_simulation(monkeypatch):
    monkeypatch.delenv("WC_BROKER_URL", raising=False)
    cell = Cell()
    assert cell.robots == (YAM(name="arm"),)
    assert cell.mode is Mode.SIM
    assert cell.playground is False
    assert (cell.host_id, cell.cell_id, cell.configuration_id) == (
        "gpu-pc", "yam-sim", "yam-simulation")
    assert cell.broker_url == "https://api.worldcompute.org"


def test_explicit_flat_parameters_and_custom_role():
    cell = Cell(robots=(YAM(name="tool"),), mode=Mode.SIM, playground=True,
                broker_url="https://broker.test/")
    assert cell.robots == (YAM(name="tool"),)
    assert cell.mode is Mode.SIM
    assert cell.playground is True
    assert cell.broker_url == "https://broker.test"


def test_signature_is_explicit_keyword_only_and_statically_typed():
    signature = inspect.signature(Cell)
    assert list(signature.parameters) == ["robots", "mode", "playground", "broker_url"]
    assert all(parameter.kind is inspect.Parameter.KEYWORD_ONLY
               for parameter in signature.parameters.values())
    hints = typing.get_type_hints(Cell.__init__)
    assert hints == {"robots": tuple[YAM, ...], "mode": typing.Literal[Mode.SIM],
                     "playground": bool, "broker_url": str | None, "return": type(None)}
    assert list(inspect.signature(Cell.lease).parameters) == ["self", "timeout", "ttl_s"]
    assert signature.parameters["mode"].default is Mode.SIM
    assert signature.parameters["playground"].default is False
    with pytest.raises(TypeError):
        Cell((YAM(),))


def test_public_api_has_no_config_model_or_preset_registry():
    for name in ("CellConfig", "YAMSimulationConfig", "register_config", "get_config"):
        assert not hasattr(worldcompute, name)
        assert not hasattr(resources, name)
        assert name not in worldcompute.__all__
    assert {"Cell", "Mode", "YAM"}.issubset(worldcompute.__all__)
    assert not hasattr(Cell(), "config")


@pytest.mark.parametrize("field,value", [
    ("config", "yam-simulation"), ("host_id", "gpu-pc"), ("cell_id", "yam-sim"),
    ("configuration_id", "yam-simulation"), ("target", "simulation"), ("scene", "custom"),
])
def test_unknown_cell_arguments_are_rejected(field, value):
    with pytest.raises(TypeError, match="unexpected keyword argument"):
        Cell(**{field: value})


@pytest.mark.parametrize("robots", [(), [], [YAM()], (YAM(name="left"), YAM(name="right")), None])
def test_one_yam_in_an_immutable_tuple_is_required(robots):
    with pytest.raises(pydantic.ValidationError, match="immutable tuple of exactly one"):
        Cell(robots=robots)


@pytest.mark.parametrize("robot", [object(), {"name": "arm"}, "yam", YAM])
def test_only_an_existing_yam_instance_is_supported(robot):
    with pytest.raises(pydantic.ValidationError, match="exact YAM model"):
        Cell(robots=(robot,))


def test_yam_subclasses_cannot_extend_the_supported_robot_schema():
    class CustomYAM(YAM):
        extra_setting: int = 1

    with pytest.raises(pydantic.ValidationError, match="without subclasses"):
        Cell(robots=(CustomYAM(),))


@pytest.mark.parametrize("name", ["", "UPPER", "../arm", "arm\n", "a" * 65, 7, True, None])
def test_yam_name_is_strict_and_validated(name):
    with pytest.raises(pydantic.ValidationError):
        YAM(name=name)


def test_yam_rejects_unknown_fields_and_positional_arguments():
    with pytest.raises(pydantic.ValidationError, match="Extra inputs are not permitted"):
        YAM(name="arm", model="different")
    with pytest.raises(TypeError):
        YAM("arm")


@pytest.mark.parametrize("name", ["bad/name", 42, None])
@pytest.mark.parametrize("method", ["construct", "copy"])
def test_cell_revalidates_unchecked_yam_model_data(name, method):
    robot = (YAM.model_construct(name=name) if method == "construct"
             else YAM().model_copy(update={"name": name}))
    with pytest.raises(pydantic.ValidationError):
        Cell(robots=(robot,))


def test_cell_rejects_missing_or_injected_yam_fields():
    robot = YAM.model_construct(name="arm")
    del vars(robot)["name"]
    with pytest.raises(pydantic.ValidationError, match="supported name field"):
        Cell(robots=(robot,))
    robot = YAM().model_copy(update={"unsupported": "value"})
    with pytest.raises(pydantic.ValidationError, match="supported name field"):
        Cell(robots=(robot,))


def test_cell_keeps_a_validated_role_snapshot_separate_from_the_supplied_model():
    original = YAM(name="tool")
    cell = Cell(robots=(original,))
    assert cell.robots[0] == original
    assert cell.robots[0] is not original
    object.__setattr__(original, "name", "changed-outside-normal-frozen-api")
    assert cell.robots[0].name == "tool"


@pytest.mark.parametrize("mode", [Mode.REAL, "simulation", "physical", "sim", None, True, 1])
def test_only_explicit_sim_enum_mode_is_supported(mode):
    assert Mode.REAL.value == "physical"
    with pytest.raises(pydantic.ValidationError, match="Only Mode.SIM is supported"):
        Cell(mode=mode)


@pytest.mark.parametrize("value", [0, 1, "true", "false", None, [], object()])
def test_playground_requires_an_actual_boolean(value):
    with pytest.raises(pydantic.ValidationError, match="valid boolean"):
        Cell(playground=value)


def test_cell_bindings_and_roles_are_immutable():
    cell = Cell()
    for field, replacement in (
        ("robots", ()), ("mode", Mode.REAL), ("playground", True),
        ("broker_url", "https://other.test"), ("host_id", "other-host"),
        ("cell_id", "other-cell"), ("configuration_id", "other-config"),
    ):
        with pytest.raises(dataclasses.FrozenInstanceError):
            setattr(cell, field, replacement)
    with pytest.raises(pydantic.ValidationError, match="frozen"):
        cell.robots[0].name = "other"
    with pytest.raises(TypeError):
        cell.robots[0] = YAM(name="other")


@pytest.mark.parametrize("url", [
    "", "http://broker.test", "https://secret@broker.test", "https://broker.test/path",
    "https://broker.test?query=yes", "https://broker.test#fragment", "https://broker.test:bad",
    "https://broker.test/;parameters", "https://bad host.test", "https://broker.test\\path",
    "https://broker.test?", "https://broker.test#", 0, True,
])
def test_broker_url_requires_a_string_https_origin(url):
    with pytest.raises(pydantic.ValidationError):
        Cell(broker_url=url)


def test_explicit_broker_origin_takes_precedence_over_environment(monkeypatch):
    monkeypatch.setenv("WC_BROKER_URL", "https://environment.test/")
    assert Cell().broker_url == "https://environment.test"
    assert Cell(broker_url="https://explicit.test:8443/").broker_url == "https://explicit.test:8443"
    monkeypatch.setenv("WC_BROKER_URL", "http://invalid.test")
    with pytest.raises(pydantic.ValidationError, match="HTTPS origin"):
        Cell()


def test_lease_uses_a_fresh_declaration_and_accepts_only_lifecycle_options(monkeypatch):
    from worldcompute import leasing

    calls = []
    sentinel = object()

    def lease_factory(cell, **kwargs):
        calls.append((cell, kwargs))
        return sentinel

    monkeypatch.setattr(leasing, "LeasedSession", lease_factory)
    cell = Cell(mode=Mode.SIM)
    assert cell.lease(timeout=30, ttl_s=90) is sentinel
    assert calls == [(cell, {"target": "simulation", "timeout": 30, "ttl_s": 90})]
    assert calls[0][0] is not cell
    assert calls[0][0].robots[0] is not cell.robots[0]
    with pytest.raises(TypeError, match="unexpected keyword argument"):
        cell.lease(target="physical")


@pytest.mark.parametrize("field,value", [("mode", Mode.REAL), ("robots", (YAM.model_construct(name=5),))])
def test_lease_revalidates_a_declaration_modified_outside_the_frozen_api(monkeypatch, field, value):
    from worldcompute import leasing

    def forbidden(*args, **kwargs):
        pytest.fail("Invalid declaration reached lease construction")

    monkeypatch.setattr(leasing, "LeasedSession", forbidden)
    cell = Cell()
    object.__setattr__(cell, field, value)
    with pytest.raises(pydantic.ValidationError):
        cell.lease()
