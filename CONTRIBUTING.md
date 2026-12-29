# Contributing

Bug reports and pull requests are welcome, especially reports from plotter models other than the iDraw A3.

- **Test:** `python3 tests/sandbox_test.py` (needs `lxml`) and `python3 tests/patch_test.py`. It runs the real server against stand-in engine scripts, so no
  plotter is needed. Say in your pull request what you also tried on real hardware.
- **Dependencies:** the server is standard library plus `lxml` and `svgelements`; the page is a single HTML file with no
  build step. Please keep it that way.
- **Safety:** nothing may open the serial port while a plot is running (it resets the board). Changes that move the
  machine should say what moves and when.
- **Do not include** the maker's engine or any file from it: it has its own license.
