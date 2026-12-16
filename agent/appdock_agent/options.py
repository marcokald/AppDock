"""Validation of app options against the app's `schema` (Supervisor schema format).

Supported element types: str, password, bool, int(min,max), float(min,max), port,
email, url, match(regex), list(a|b|c), device(...). A trailing `?` marks an optional
value. Lists are written as `[type]`, nested dicts as `{key: type}`.
"""

from __future__ import annotations

import logging
import re
from typing import Any

_LOGGER = logging.getLogger(__name__)

_ELEMENT = re.compile(
    r"^(?P<type>str|password|bool|int|float|port|email|url|match|list|device)"
    r"(?:\((?P<args>.*)\))?(?P<optional>\?)?$"
)
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_URL = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*://\S+$")


class OptionsError(ValueError):
    pass


def _range(args: str | None) -> tuple[float | None, float | None]:
    if not args:
        return None, None
    lo, _, hi = args.partition(",")
    return (float(lo) if lo.strip() else None, float(hi) if hi.strip() else None)


def _check_element(path: str, spec: str, value: Any) -> Any:
    m = _ELEMENT.match(spec)
    if not m:
        raise OptionsError(f"{path}: unsupported schema type '{spec}'")
    typ, args = m["type"], m["args"]

    if typ in ("str", "password"):
        if not isinstance(value, (str, int, float)) or isinstance(value, bool):
            raise OptionsError(f"{path}: expected a string")
        value = str(value)
        lo, hi = _range(args)
        if lo is not None and len(value) < lo:
            raise OptionsError(f"{path}: shorter than {int(lo)} characters")
        if hi is not None and len(value) > hi:
            raise OptionsError(f"{path}: longer than {int(hi)} characters")
        return value
    if typ == "bool":
        # Same coercion as voluptuous' Boolean(), which the Supervisor uses.
        if isinstance(value, str):
            lowered = value.strip().lower()
            if lowered in ("1", "true", "yes", "on", "enable"):
                return True
            if lowered in ("0", "false", "no", "off", "disable"):
                return False
        if isinstance(value, bool):
            return value
        if isinstance(value, int) and value in (0, 1):
            return bool(value)
        raise OptionsError(f"{path}: expected true or false")
    if typ in ("int", "port"):
        if isinstance(value, bool):
            raise OptionsError(f"{path}: expected an integer")
        try:
            value = int(value)
        except (TypeError, ValueError) as err:
            raise OptionsError(f"{path}: expected an integer") from err
        lo, hi = (1, 65535) if typ == "port" else _range(args)
        if (lo is not None and value < lo) or (hi is not None and value > hi):
            raise OptionsError(f"{path}: {value} out of range")
        return value
    if typ == "float":
        try:
            value = float(value)
        except (TypeError, ValueError) as err:
            raise OptionsError(f"{path}: expected a number") from err
        lo, hi = _range(args)
        if (lo is not None and value < lo) or (hi is not None and value > hi):
            raise OptionsError(f"{path}: {value} out of range")
        return value
    if typ == "email":
        if not isinstance(value, str) or not _EMAIL.match(value):
            raise OptionsError(f"{path}: not a valid email address")
        return value
    if typ == "url":
        if not isinstance(value, str) or not _URL.match(value):
            raise OptionsError(f"{path}: not a valid URL")
        return value
    if typ == "match":
        value = "" if value is None else str(value)
        if not re.fullmatch(args or "", value):
            raise OptionsError(f"{path}: does not match {args}")
        return value
    if typ == "list":
        choices = (args or "").split("|")
        if str(value) not in choices:
            raise OptionsError(f"{path}: must be one of {', '.join(choices)}")
        return str(value)
    if typ == "device":
        if not isinstance(value, str) or not value.startswith("/dev/"):
            raise OptionsError(f"{path}: expected a /dev/ path")
        return value
    raise OptionsError(f"{path}: unsupported type {typ}")  # pragma: no cover


def _is_optional(spec: Any) -> bool:
    return isinstance(spec, str) and spec.endswith("?")


def _check(path: str, spec: Any, value: Any) -> Any:
    if isinstance(spec, dict):
        if not isinstance(value, dict):
            raise OptionsError(f"{path}: expected a mapping")
        return validate(spec, value, _prefix=path)
    if isinstance(spec, list):
        if not isinstance(value, list):
            raise OptionsError(f"{path}: expected a list")
        if not spec:
            return value
        return [_check(f"{path}[{i}]", spec[0], v) for i, v in enumerate(value)]
    return _check_element(path, spec, value)


def validate(schema: Any, options: dict[str, Any], _prefix: str = "") -> dict[str, Any]:
    """Validate options and return a cleaned copy. `schema: false` disables validation."""
    if schema is False or schema is None:
        return dict(options)
    if not isinstance(options, dict):
        raise OptionsError("options must be a mapping")
    cleaned: dict[str, Any] = {}
    for key, value in options.items():
        path = f"{_prefix}.{key}" if _prefix else key
        if key not in schema:
            # The Supervisor drops unknown options with a warning; do the same.
            _LOGGER.warning("Ignoring unknown option %s", path)
            continue
        if value is None:
            if _is_optional(_first(schema[key])):
                continue
            raise OptionsError(f"{path}: required option missing")
        cleaned[key] = _check(path, schema[key], value)
    for key, spec in schema.items():
        if key not in cleaned and not _is_optional(_first(spec)):
            path = f"{_prefix}.{key}" if _prefix else key
            raise OptionsError(f"{path}: required option missing")
    return cleaned


def _first(spec: Any) -> Any:
    """A list schema is optional when its element type is, like ["str?"]."""
    return spec[0] if isinstance(spec, list) and spec else spec


def device_values(schema: Any, options: dict[str, Any]) -> list[str]:
    """Device paths chosen in options of type device(...).

    The Supervisor passes these devices into the container; the user picked them
    explicitly, which counts as approval.
    """
    found: list[str] = []
    if not isinstance(schema, dict) or not isinstance(options, dict):
        return found
    for key, spec in schema.items():
        value = options.get(key)
        if isinstance(spec, str) and spec.startswith("device") and isinstance(value, str):
            if value.startswith("/dev/"):
                found.append(value)
        elif isinstance(spec, dict) and isinstance(value, dict):
            found += device_values(spec, value)
        elif isinstance(spec, list) and spec and isinstance(value, list):
            for item in value:
                if isinstance(spec[0], dict):
                    found += device_values(spec[0], item)
                elif isinstance(spec[0], str) and spec[0].startswith("device") and isinstance(item, str):
                    found.append(item)
    return found


def dev_paths(options: Any) -> list[str]:
    """Every string option value that is a /dev/ path, at any depth."""
    if isinstance(options, str):
        return [options] if options.startswith("/dev/") else []
    if isinstance(options, dict):
        return [p for v in options.values() for p in dev_paths(v)]
    if isinstance(options, list):
        return [p for v in options for p in dev_paths(v)]
    return []
