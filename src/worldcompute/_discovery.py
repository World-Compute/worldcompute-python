"""Validate versioned discovery and conservatively age runtime observations."""

from __future__ import annotations

import copy
import datetime
import math
import re
import time
import typing

from .session import ControlsError


_READINESS_FIELDS = frozenset({
    'state', 'reason', 'observed_at', 'age_s', 'max_age_s', 'fresh', 'runtime_id',
    'configuration_revision', 'checks', 'admission',
})
_CHECKS = ('physics_running', 'controls_fresh', 'gateway_connected', 'control_available')
_CHECK_REASONS = ('physics_not_advancing', 'feedback_stale', 'gateway_disconnected', 'control_busy')
_EMPTY_REASONS = frozenset({'runtime_not_checked', 'observation_missing',
                            'observation_invalid', 'binding_mismatch'})
_REASON_STATES = {
    'ready': 'ready',
    'runtime_not_checked': 'unknown',
    'observation_missing': 'unknown',
    'observation_invalid': 'unavailable',
    'binding_mismatch': 'unavailable',
    'observation_stale': 'unavailable',
    'runtime_unavailable': 'unavailable',
    **dict.fromkeys(_CHECK_REASONS, 'unavailable'),
}
_REVISION = re.compile(r'sha256:[a-f0-9]{64}')
_RUNTIME_ID = re.compile(r'[a-f0-9]{32}')
_TIMESTAMP = re.compile(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)')
_MAX_AGE_S = 10


def _invalid() -> typing.NoReturn:
    # Never include response contents in diagnostics.
    raise ControlsError('Cell broker returned an invalid or unsupported discovery catalog')


def _object(value: object, *text_fields: str) -> dict[str, typing.Any]:
    if not isinstance(value, dict):
        _invalid()
    for name in text_fields:
        if not isinstance(value.get(name), str) or not value[name].strip():
            _invalid()
    return value


def _items(value: object, *, nonempty: bool = False) -> list[typing.Any]:
    if not isinstance(value, list) or (nonempty and not value):
        _invalid()
    return value


def _seconds(value: object) -> float:
    if type(value) not in (int, float) or value < 0:
        _invalid()
    try:
        if not math.isfinite(value):
            _invalid()
        return float(value)
    except OverflowError:
        _invalid()


def _timestamp(value: object) -> float:
    if not isinstance(value, str) or not _TIMESTAMP.fullmatch(value):
        _invalid()
    try:
        parsed = datetime.datetime.fromisoformat(value.replace('Z', '+00:00'))
        return parsed.timestamp()
    except (ValueError, OverflowError, OSError):
        _invalid()


def _readiness(value: object, revision: str, *, elapsed_s: float, now_s: float) -> None:
    """Validate complete v2 evidence, then only reduce its apparent readiness."""
    readiness = _object(value, 'state', 'reason')
    if (set(readiness) != _READINESS_FIELDS or not _REVISION.fullmatch(revision)
            or readiness['configuration_revision'] != revision
            or readiness['admission'] != 'not_reserved'
            or type(readiness['fresh']) is not bool
            or _seconds(readiness['max_age_s']) != _MAX_AGE_S
            or _REASON_STATES.get(readiness['reason']) != readiness['state']):
        _invalid()
    checks = _object(readiness['checks'])
    if set(checks) != set(_CHECKS) or any(value is not None and type(value) is not bool
                                        for value in checks.values()):
        _invalid()
    runtime_id = readiness['runtime_id']
    if runtime_id is not None and (not isinstance(runtime_id, str) or not _RUNTIME_ID.fullmatch(runtime_id)):
        _invalid()
    reason = readiness['reason']
    if reason in _EMPTY_REASONS:
        if (readiness['fresh'] or any(readiness[field] is not None
                                      for field in ('observed_at', 'age_s', 'runtime_id'))
                or any(value is not None for value in checks.values())):
            _invalid()
        return

    observed_s = _timestamp(readiness['observed_at'])
    age_s = _seconds(readiness['age_s'])
    utc_age_s = now_s - observed_s
    if utc_age_s < -1:
        _invalid()
    if reason == 'observation_stale':
        if readiness['fresh'] or age_s < _MAX_AGE_S or any(value is not None for value in checks.values()):
            _invalid()
    else:
        if not readiness['fresh'] or age_s >= _MAX_AGE_S:
            _invalid()
        expected = 'runtime_unavailable' if runtime_id is None else next(
            (reason for check, reason in zip(_CHECKS, _CHECK_REASONS, strict=True)
             if checks[check] is not True), 'ready')
        if reason != expected:
            _invalid()

    # A received age is a lower bound. Include the entire local request duration
    # and the observation's UTC age; never refresh an old result by receiving it.
    updated_age_s = max(age_s + elapsed_s, utc_age_s, 0.0)
    if not math.isfinite(updated_age_s):
        _invalid()
    readiness['age_s'] = updated_age_s
    if updated_age_s >= _MAX_AGE_S:
        readiness.update(state='unavailable', reason='observation_stale', fresh=False,
                         checks=dict.fromkeys(_CHECKS))


def validate_discovery(value: object, *, version: int = 1, elapsed_s: float = 0,
                       now_s: float | None = None) -> dict[str, typing.Any]:
    """Validate a requested catalog version without creating a cell session.

    Version 1 retains its existing readable-field checks and additive metadata.
    Version 2 requires the complete readiness contract and conservatively ages
    observations. Its returned copy leaves the received snapshot unchanged.
    """
    catalog = _object(value)
    if (type(version) is not int or version not in (1, 2)
            or type(catalog.get('schema_version')) is not int or catalog['schema_version'] != version):
        _invalid()
    if version == 2:
        elapsed_s = _seconds(elapsed_s)
        now_s = time.time() if now_s is None else now_s
        if type(now_s) not in (float, int) or not math.isfinite(now_s):
            _invalid()
        catalog = copy.deepcopy(catalog)
    for cell_value in _items(catalog.get('cells')):
        cell = _object(cell_value, 'id', 'name', 'access')
        if cell['access'] not in ('observe', 'control'):
            _invalid()
        for source_value in _items(cell.get('sources')):
            source = _object(source_value, 'host_id', 'status', 'checked_at')
            if source['status'] == 'unavailable':
                _object(source, 'reason')
                if any(field in source for field in ('configurations', 'catalog_revision', 'loaded_at')):
                    _invalid()
                continue
            if source['status'] != 'ok':
                _invalid()
            _object(source, 'catalog_revision', 'loaded_at')
            for config_value in _items(source.get('configurations')):
                config = _object(config_value, 'id', 'name', 'revision')
                if not isinstance(config.get('description'), str):
                    _invalid()
                for component_value in _items(config.get('components'), nonempty=True):
                    component = _object(component_value, 'id', 'kind')
                    if component['kind'] not in ('physical', 'simulated'):
                        _invalid()
                for target_value in _items(config.get('execution_targets'), nonempty=True):
                    target = _object(target_value, 'id')
                    for component_id in _items(target.get('component_ids'), nonempty=True):
                        if not isinstance(component_id, str) or not component_id.strip():
                            _invalid()
                    if version == 2:
                        _readiness(target.get('readiness'), config['revision'], elapsed_s=elapsed_s, now_s=now_s)
                    else:
                        _object(target.get('readiness'), 'state', 'reason')
    return catalog
