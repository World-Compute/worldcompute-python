"""Typed local presets without authentication, publication, or host activity."""

from __future__ import annotations

import dataclasses
import uuid

import pytest

from worldcompute import Cell, CellConfig, YAM, YAMSimulationConfig, get_config, register_config


def preset_name() -> str:
    return f"test-{uuid.uuid4().hex}"


def test_default_and_builtin_preset_select_the_existing_single_yam_configuration(monkeypatch):
    monkeypatch.delenv("WC_BROKER_URL", raising=False)
    first, second = Cell(), Cell()
    assert first.config == get_config("yam-simulation") == YAMSimulationConfig()
    assert first.config is not second.config
    assert (first.host_id, first.cell_id, first.config.configuration_id) == (
        "gpu-pc", "yam-sim", "yam-simulation")
    assert first.robots == (YAM(name="arm"),)
    assert first.broker_url == "https://api.worldcompute.org"


def test_frozen_subclass_and_registration_preserve_the_typed_instance():
    @dataclasses.dataclass(frozen=True)
    class LabConfig(YAMSimulationConfig):
        host_id: str = "lab-host"
        cell_id: str = "lab-cell"
        configuration_id: str = "existing-yam"
        robots: tuple[YAM, ...] = (YAM(name="tool"),)
        local_note: str = "Used only by this trajectory program"

    preset = LabConfig()
    name = preset_name()
    assert register_config(name, preset) is preset
    assert get_config(name) is preset
    cell = Cell(config=get_config(name))
    assert cell.config is preset
    assert (cell.host_id, cell.cell_id, cell.robots) == ("lab-host", "lab-cell", (YAM("tool"),))
    assert cell.config.local_note == preset.local_note


def test_explicit_base_config_is_valid():
    preset = CellConfig(host_id="gpu-pc", cell_id="yam-sim",
                        configuration_id="yam-simulation", robots=(YAM("gripper"),))
    assert Cell(config=preset).robots == (YAM("gripper"),)


def test_duplicate_registration_does_not_replace_an_existing_preset():
    name = preset_name()
    original = register_config(name, YAMSimulationConfig())
    for replacement in (original, YAMSimulationConfig(host_id="other-host")):
        with pytest.raises(ValueError, match="already registered"):
            register_config(name, replacement)
    assert get_config(name) is original
    with pytest.raises(ValueError, match="already registered"):
        register_config("yam-simulation", YAMSimulationConfig())


def test_unknown_preset_has_a_clear_error():
    name = preset_name()
    with pytest.raises(KeyError, match=f"Unknown configuration preset '{name}'"):
        get_config(name)


@pytest.mark.parametrize("value", ["yam-simulation", {}, None, YAM(), YAMSimulationConfig])
def test_only_config_instances_are_accepted(value):
    with pytest.raises(TypeError, match="CellConfig instance"):
        Cell(config=value)
    with pytest.raises(TypeError, match="CellConfig instance"):
        register_config(preset_name(), value)


@pytest.mark.parametrize("field", ["host_id", "cell_id", "configuration_id"])
@pytest.mark.parametrize("value", ["", "UPPER", "../escape", "a" * 65, 4, None])
def test_invalid_configuration_bindings_are_rejected(field, value):
    with pytest.raises(ValueError, match=field):
        YAMSimulationConfig(**{field: value})


def test_cell_id_retains_the_broker_length_limit():
    with pytest.raises(ValueError, match="cell_id must be at most 63"):
        YAMSimulationConfig(cell_id="a" * 64)
    assert YAMSimulationConfig(host_id="a" * 64, configuration_id="b" * 64)


@pytest.mark.parametrize("robots", [(), [], [YAM()], (YAM("left"), YAM("right")), (object(),), None])
def test_one_yam_and_immutable_robot_tuple_are_required(robots):
    with pytest.raises(ValueError, match="immutable tuple of exactly one"):
        YAMSimulationConfig(robots=robots)


@pytest.mark.parametrize("name", ["", "UPPER", "../arm", "a" * 65, None])
def test_role_and_preset_names_are_validated(name):
    with pytest.raises(ValueError, match="YAM name"):
        YAM(name)
    with pytest.raises(ValueError, match="preset name"):
        register_config(name, YAMSimulationConfig())
    with pytest.raises(ValueError, match="preset name"):
        get_config(name)


@pytest.mark.parametrize("changes", [
    {"host_id": "bad/host"}, {"cell_id": "a" * 64}, {"configuration_id": "UPPER"},
    {"robots": [YAM()]}, {"robots": (YAM("left"), YAM("right"))},
])
def test_cell_and_registration_revalidate_subclasses_that_skip_post_init(changes):
    @dataclasses.dataclass(frozen=True)
    class UncheckedConfig(YAMSimulationConfig):
        def __post_init__(self):
            pass

    preset = UncheckedConfig(**changes)
    with pytest.raises(ValueError):
        Cell(config=preset)
    name = preset_name()
    with pytest.raises(ValueError):
        register_config(name, preset)
    with pytest.raises(KeyError, match="Unknown configuration preset"):
        get_config(name)


def test_nested_yam_name_is_revalidated_if_a_subclass_skips_validation():
    @dataclasses.dataclass(frozen=True)
    class UncheckedYAM(YAM):
        def __post_init__(self):
            pass

    with pytest.raises(ValueError, match="YAM name"):
        YAMSimulationConfig(robots=(UncheckedYAM(name="bad/name"),))


def test_presets_roles_and_cell_bindings_are_immutable():
    preset = YAMSimulationConfig()
    cell = Cell(config=preset)
    for value, field, replacement in (
        (preset, "host_id", "other-host"), (preset, "robots", (YAM("other"),)),
        (preset.robots[0], "name", "other"), (cell, "config", YAMSimulationConfig()),
        (cell, "host_id", "other-host"), (cell, "cell_id", "other-cell"), (cell, "robots", ()),
    ):
        with pytest.raises(dataclasses.FrozenInstanceError):
            setattr(value, field, replacement)
    with pytest.raises(TypeError):
        preset.robots[0] = YAM("other")


@pytest.mark.parametrize("field,value", [("host_id", "gpu-pc"), ("cell_id", "yam-sim"), ("robots", (YAM(),))])
def test_cell_does_not_accept_duplicate_binding_arguments(field, value):
    with pytest.raises(TypeError, match="unexpected keyword argument"):
        Cell(**{field: value})


@pytest.mark.parametrize("url", [
    "", "http://broker.test", "https://secret@broker.test", "https://broker.test/path",
    "https://broker.test?query=yes", "https://broker.test#fragment", "https://broker.test:bad",
    "https://broker.test/;parameters", "https://bad host.test", "https://broker.test\\path", 0,
])
def test_broker_url_must_be_an_https_origin(url):
    with pytest.raises(ValueError, match="HTTPS origin"):
        Cell(broker_url=url)


def test_explicit_broker_origin_takes_precedence_over_environment(monkeypatch):
    monkeypatch.setenv("WC_BROKER_URL", "https://environment.test/")
    assert Cell().broker_url == "https://environment.test"
    assert Cell(broker_url="https://explicit.test:8443/").broker_url == "https://explicit.test:8443"
    monkeypatch.setenv("WC_BROKER_URL", "http://invalid.test")
    with pytest.raises(ValueError, match="HTTPS origin"):
        Cell()
