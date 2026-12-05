"""Helpers for reading settings out of the environment."""


class ConfigError(Exception):
    """A setting is missing or malformed; the service must not start."""


def required(name: str, value: str) -> str:
    """Return `value`, or raise ConfigError when it is empty or blank.

    Callers read the raw value with `environ.get(name, "")` and pass it here,
    so an unset variable and an empty one fail the same way.
    """
    if not value.strip():
        raise ConfigError(f"{name} is not set")
    return value


def integer(name: str, value: str) -> int:
    try:
        return int(value)
    except ValueError:
        raise ConfigError(f"{name} must be an integer, got {value!r}") from None
