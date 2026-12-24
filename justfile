# Plotmaster tasks (https://just.systems)
test:
    python3 tests/sandbox_test.py

run:
    PLOTMASTER_PORT=8080 ~/idraw/venv/bin/python server/server.py

check-engine:
    ~/idraw/venv/bin/python tools/patch_engine.py --check
