# Plotmaster tasks (https://just.systems)
venv := env_var_or_default('PLOTMASTER_ENGINE', env_var('HOME') / '.local/share/plotmaster') / 'venv'

test:
    python3 tests/sandbox_test.py
    python3 tests/patch_test.py
    python3 tests/timing_test.py

run:
    PLOTMASTER_PORT=8080 {{venv}}/bin/python server/server.py

check-engine:
    {{venv}}/bin/python tools/patch_engine.py --check
