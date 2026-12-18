**Title:** Disable `cc-plugin-flag` and `cc-plugin-flag-gate` built-in plugins during eval runs

**Summary**

Adds two more built-in plugins, `cc-plugin-flag@builtin` and `cc-plugin-flag-gate@builtin`, to the list that `run-evals.py` disables when generating eval settings. This keeps eval runs isolated from built-in plugin behavior, the same way the telemetry, privacy and verbs plugins are already handled.

**Changes**

- `scripts/run-evals.py`: appended `cc-plugin-flag@builtin` and `cc-plugin-flag-gate@builtin` to the disabled built-in plugins tuple.
- `scripts/test_evals.py`: updated `test_settings_disable_the_builtin_plugins_and_keep_the_deny_list` so the expected `enabledPlugins` map includes both new entries set to `False`.

**Why**

Built-in plugins that are left enabled can inject hooks, tools or prompt content into eval sessions. That makes results depend on the plugin set of whatever client version is installed, not on the behavior under test. Disabling the flag plugins keeps eval runs deterministic and comparable with earlier runs.

**Testing**

- `python scripts/test_evals.py`: the updated settings test passes and confirms both plugins are written as disabled and the `Read(**/.env)` deny rule is still present.
