# Plotmaster

<img src="web/plotmaster.svg" width="56" align="right" alt="Plotmaster logo">

A small web page and service that runs an **iDraw (DrawCore) pen plotter** from a Raspberry Pi or any Linux box it is
plugged into. Drop SVG drawings in a shared folder, open the page, pick a layer, and plot it.

It drives the plotter through the maker's own command-line engine (`idrawcli`), so motion, pen heights and speeds are the
maker's, not reimplemented. Plotmaster adds the workflow around it:

- **Home**, **Plot**, **Pause / Resume** and **Cancel** from any browser on the network.
- **Files and layers:** the newest drawings from a folder, one layer plotted at a time (vsketch integer layers, Inkscape
  layers, or the whole drawing), a live SVG preview with the pen's reach drawn on it, and a block on anything that would
  leave the reachable area.
- **Progress:** a bar by path length (real, counted from what is sent to the board), plot time, time left and a
  "done at" clock. The estimate learns your machine from the plots you run, and the time left adjusts to the current plot.
- **Tiling:** several copies of one drawing on a sheet, each layer gathered across all copies, so each pen is fitted once and
  the paper stays put.
- **Room for pen offsets:** a drawing closer than 5 mm (set in **Settings**) to the home edges is moved in when loaded,
  all layers together, as far as it still fits, so that a pen held further from home can still be lined up. The page
  says when it moved, and warns where less room than that is left.
- **vpype** (optional): paths merged, simplified and reordered before plotting.
- **Multi-pen plot:** guided steps that draw a small mark with each pen, let you line the next pen up against it and
  remember each pen's offset (no homing).
- **Notifications** by webhook (Home Assistant, ntfy, anything that takes JSON): layer or plot complete, plot failed or
  stalled, homing failed, progress milestones.
- **Failure detection:** a watcher reports a USB reset or a stalled plot even when nobody has the page open.

> **No login.** Anyone who can reach the page can move the plotter. Keep it on a trusted LAN. See [Security](#security).

Status: built for and tested on one machine (iDrawHome A3, Raspberry Pi 3 B, Debian 13). Other models of the DrawCore
family are untested; see [What is not verified](#what-is-not-verified).

## Contents
[Requirements](#requirements) · [Get the engine](#get-the-engine) · [Install](#install) · [The engine patches](#the-engine-patches) · [Configuration](#configuration) · [Using it](#using-it) ·
[Tiling and vpype](#tiling-and-vpype) · [Start mark](#start-mark) · [Ink on the bed](#ink-on-the-bed) · [Multi-pen plot](#multi-pen-plot) · [Notifications](#notifications) · [How it works](#how-it-works) · [API](#api) ·
[Files](#files-and-data) · [Tests](#tests) · [Troubleshooting](#troubleshooting) · [Security](#security) ·
[License](#license)

## Requirements
- A **DrawCore-based iDraw plotter** (iDrawHome A3 tested), connected by USB (`1a86:8040`, appears as `/dev/ttyACM0`).
- Linux with **Python 3.9 or newer** (3.13 tested) and `python3-venv`. A Raspberry Pi 3 B is enough.
- The maker's engine, **not included**: you download your own copy ([Get the engine](#get-the-engine)).
- Python packages, installed by `install.sh`: `lxml`, `svgelements` (and the engine's own: `pyserial` and others).
- A user in the `dialout` group (serial access). Optional: Samba, to drop files from Windows.

## Get the engine
Plotmaster does not ship the plotter maker's software. Download it from the maker before installing:
1. Open <https://idrawpenplotter.com/pages/downloads>.
2. In the software update log, find **"idrawcli & pyidraw Python API Release"** (v2.2.11) and follow **here**.
3. Download `idraw_api_0.1.0.dev0_customer_online.zip` and copy it to the machine the plotter is plugged into. Keep it:
   you need it again to reinstall.

`install.sh` takes the zip as it is (or the `.whl` in its `dist/` folder). Version 0.1.0.dev0 is the only one tested.
Its own notices say the core engine is GPL-2.0-or-later (derived from AxiDraw) and the command-line shell and DrawCore
serial files are MIT; read the license files in the zip.

## Install
```sh
git clone https://github.com/aaronbieber/plotmaster.git ~/plotmaster
cd ~/plotmaster
./install.sh --engine /path/to/idraw_api_0.1.0.dev0_customer_online.zip --service
```
Run it as the user Plotmaster should run as (not root). `install.sh` does the following (read it first; it is short):
1. creates the engine environment `~/.local/share/plotmaster/venv` and installs the engine and `requirements.txt` into it;
2. applies the two engine fixes ([The engine patches](#the-engine-patches));
3. creates the drawings folder (`~/drawings`) and your config files in `~/.config/plotmaster/` (existing ones are kept);
4. with `--service`: installs `/etc/systemd/system/plotmaster.service`, enables it at boot and starts it.

Then, by hand:
1. **Serial access:** `sudo usermod -aG dialout $USER`, then log in again.
2. **Check your pen settings** in `~/.config/plotmaster/idrawcli-settings.py` (speeds, pen heights; see [Configuration](#configuration)).
3. **Open the page** at `http://<host>/` (port 80 by default). Press **Home** with the pen head free to move to the
   top-left corner.
4. **Drop a drawing** in `~/drawings` (see Samba, next) and refresh the list.

### Upgrade and uninstall
```sh
cd ~/plotmaster && git pull && ./install.sh --service   # restarts the service; refuses while a plot is running or paused
./uninstall.sh                                          # removes the service and engine; keeps your files
```
After an upgrade press **Home** again. Add `--purge` to `uninstall.sh` to delete your settings and history too.

### Share the drawings folder with Windows (optional)
`deploy/smb-drawings.conf` is a ready `[drawings]` share. Append it to `/etc/samba/smb.conf`, change the user and path,
then `sudo apt install samba`, `sudo smbpasswd -a <user>` and `sudo systemctl restart smbd`. Windows 11 blocks guest
shares, so a password is needed. The drawings are then at `\\<host>\drawings`. The page itself names the folder
on the plotter machine (for example `~/drawings`); how you reach it from your computer is up to you.

### Without the installer
```sh
python3 -m venv ~/.local/share/plotmaster/venv
~/.local/share/plotmaster/venv/bin/pip install /path/to/unzipped/dist/idraw_api-0.1.0.dev0-py3-none-any.whl -r requirements.txt
~/.local/share/plotmaster/venv/bin/python tools/patch_engine.py
PLOTMASTER_PORT=8080 ~/.local/share/plotmaster/venv/bin/python server/server.py
```
Run the server with the **engine's Python** (the venv), so it finds `lxml` and `svgelements`.

### Power and cabling (Raspberry Pi)
The plotter's USB board plus the Pi is a marginal load for weak supplies. If the kernel logs `Under-voltage detected`
(`vcgencmd get_throttled`), use a good 5 V supply and a short, thick cable. A power dip during a plot can reset the board
and Plotmaster will report it, but it cannot prevent it.

## The engine patches
Plotmaster changes **two lines in your installed copy of the maker's engine**. `install.sh` does this with
`tools/patch_engine.py`. Without them, connecting can fail and commands can be silently lost.

**The main problem, simply:** the engine can quit before it has finished passing on its instructions, so the plotter
never gets them. The patch makes it send one instruction, wait for "got it", then send the next.

| File (in `idrawinternal/drawcore_plotink/`) | Change | Why |
|---|---|---|
| `drawcore_serial.py` | Do not start the background send queue | The engine queues lines for a background thread. Manual commands (Home, raise pen) exit without waiting for it, so queued lines are discarded. Seen on a real plotter (Home did nothing) and reproduced with a simulated board: 4 of 5 lines arrived unpatched, 5 of 5 patched. |
| `bt_connect.py` | `PROBE_READ_TIMEOUT` 5.0 to 1.5 seconds | Opening the port resets the board, which misses the first version request. The engine waited 5 s before asking again, and the connection failed (DrawCore firmware 2.09). |

Turning the queue off also affects plots, which had no fault: they are sent one line at a time.

**How it is applied.** The script finds each line by pattern. It changes both files or neither, saves the maker's
version as `*.orig`, and reads the result back. If the code does not match (a different engine version, say) it prints
what it expected and what it found, `install.sh` stops, and the service is not installed or restarted.

**If something goes wrong**
```sh
cd ~/plotmaster
~/.local/share/plotmaster/venv/bin/python tools/patch_engine.py --check    # are the fixes in place?
~/.local/share/plotmaster/venv/bin/python tools/patch_engine.py            # apply them
journalctl -u plotmaster -n 100                                             # what the service saw
```
- **Home or Pen up does nothing, or "could not connect":** run the check above first.
- **After installing a different engine**, by `install.sh` or by hand, run the check again.
- **To undo**, rename each `*.orig` back over its file, in the folder the script prints.
- The patterns are at the top of [`tools/patch_engine.py`](tools/patch_engine.py).

## Configuration
All settings are environment variables. With the service, put them in `~/.config/plotmaster/plotmaster.env` (one `NAME=value` per
line; see `deploy/plotmaster.env.example`) and `sudo systemctl restart plotmaster` **when no plot is running** (a restart
kills the plot in progress).

| Variable | Default | Meaning |
|---|---|---|
| `PLOTMASTER_PORT` | `80` | HTTP port. Ports below 1024 need the unit's `CAP_NET_BIND_SERVICE` (already in it). |
| `PLOTMASTER_ENGINE` | `~/.local/share/plotmaster` | Folder holding `venv/` with `idrawcli`. |
| `PLOTMASTER_DRAWINGS` | `~/drawings` | Folder scanned for `*.svg` (newest first). |
| `PLOTMASTER_CONFIG_DIR`, `_STATE_DIR`, `_CACHE_DIR`, `_DATA_DIR` | XDG folders | Override where files are kept (see [Files](#files-and-data)). |
| `PLOTMASTER_TTY` | `/dev/ttyACM0` | Serial device, used to spot a USB reset or loss. The engine finds the board by itself. |
| `PLOTMASTER_SETTINGS` | your copy in the config folder, else `config/idrawcli-settings.py` | Base engine settings file. Never written. Plotmaster adds the values saved in **Settings** (speeds, pen lift) and gives the engine the result, `engine-settings.py` in the cache folder. |
| `PLOTMASTER_ORIGIN_SETTINGS` | the same, `idrawcli-origin-settings.py` | Base file for **Home** only (generated the same way, `engine-origin-settings.py`). |
| `PLOTMASTER_TOOLS` | `tools/` | Where the helper scripts are (tests use stand-ins). |

**Plotter model and margins** (**Settings, Machine**). The model is the list the iDraw Inkscape extension offers (A4, A3,
A2, A1, A0). It sets the travel the engine assumes, including **how far Home moves** from the limit switches, so check
it before pressing Home. Travel (mm): A4 300 x 210 (the engine homes 5 mm short), A3 430 x 297, A2 594 x 432, A1
864 x 594, A0 1189 x 841. The **X and Y margins** are what the head cannot use at the far (right and bottom) ends; home,
the top-left corner, has none. Reach = travel minus margins. On the author's A3 the margins are 22 (the pen holder meets
the frame past x = 408) and 2 (Home stops 2 mm short of 297). Only that A3 has been tried.

**Engine settings** (`~/.config/plotmaster/idrawcli-settings.py`, plain `name = value` lines read by the engine): `model` (2 = A3),
`accel`, `speed_pendown`, `speed_penup`, `pen_pos_up`, `pen_pos_down`, `pen_rate_raise`, `pen_rate_lower`,
`pen_delay_down`, `pen_delay_up`, `reordering` (0 keeps drawing order), `port_config`. The shipped file holds values
for an A3 (pen down at 2000 mm/min, pen up at 8000, Z 0.5 up and 5.0 down). 

**Changing them from the page.** **Settings** (gear) lists nine of these values: `speed_pendown`, `speed_penup`, `accel`,
`pen_pos_up`, `pen_pos_down`, `pen_rate_raise`, `pen_rate_lower`, `pen_delay_down`, `pen_delay_up`, each with the value in
the file beside it. **Save machine settings** keeps what differs from the file in `settings.json` (config folder), writes
`engine-settings.py` and `engine-origin-settings.py` in the cache folder (your base file plus one override line per changed value) and
uses them from the next plot, move or Home; saved values survive restarts. **Back to file values** drops the overrides.
While a plot or move is running or paused, the section is locked with a note saying why (and the server refuses
changes), since a resume must use the settings it started with.
The accepted ranges (for example speeds 50 to 20000, positions 0 to 100) are sanity checks chosen for Plotmaster, not the
engine's limits, and the engine's units for the pen positions, rates and delays are not documented here. Change pen
heights in small steps with the head clear of the paper. The other values in the file (`model`, `reordering`,
`port_config`, `y_travel_V3A3`) are edited in the file.

## Using it
1. **Home** (Connection panel) moves the head to the top-left corner. Do this after power-up and after any abort or
   error; the page tells you when it is needed. Tape the paper with its top-left corner at that spot.
2. **Pick a file** in the Files panel. The newest is selected at first; your choice of file and layer is remembered in the
   browser. The Status panel lists the layers, the page size and an approximate plot time per layer.
3. **Pick a layer** and press **Plot**. Put the right pen in first: it starts at once.
4. **Pause** stops after the current move and lifts the pen (do not move the head by hand); **Resume** continues exactly
   where it stopped; **Cancel** kills the job, resets the board and lifts the pen, after which you must Home again.
5. When a layer finishes the head returns to the home corner. Change the pen, pick the next layer, plot.

Refreshing or closing the page never affects a running plot. After a plot the head is back at the home corner and the
page stays "Homed", so you can plot the next layer without homing again.

**Layers.** Groups labelled with an integer (vsketch's layers) are layers; otherwise Inkscape layers (a hidden "page
bounds" layer is ignored); otherwise the whole drawing is one layer. Only the chosen layer is sent to the engine; the
others are hidden in a copy.

**Pen up**, in the Connection panel, raises the pen.

## Tiling and vpype
Tick **Enable tiling** (off by default) in the **Layout** panel to set columns, rows, number of copies, gap between copies and a 90° turn, per drawing.
With more than one place (or a turn) the copies are laid out on an A3 landscape sheet (420 x 297 mm), and layer 1 of
every copy becomes one layer, and so on. Copies past the pen's reach are outlined in red and block the layer. The source
SVG is never changed. Art outside every layer of a layered drawing would be plotted with every pen; the panel warns.
With no gap, neighboring borders are drawn twice. The start mark and pen offset belong to the plotter,
not to a drawing or layout.

**vpype** is found at `~/.local/share/plotmaster/vpype`, in the engine environment or on `PATH` (`install.sh --vpype` installs
it). **Settings, Drawing preparation** holds the path override, the commands (default
`linemerge linesimplify reloop linesort`), the on/off default, the tiling defaults and a test button. It runs only while
the plotter is idle, and Plot and Test wait for it. Prepared sheets are cached in `prepared/` in the cache folder.

## Paper and the preview
The **Layout** panel's **Paper** list (US and ISO sizes, Super B, 12 x 12 in, or Custom; landscape or portrait) says what is
taped down, with its top-left corner at home. It is one setting for the plotter, whatever drawing is selected (tiling is
remembered per drawing). The default is A3 landscape. The preview shows everything the pen
can reach and the whole sheet, whichever is longer on each axis; a sheet bigger than the reach gets a solid dark
outline. The dashed red line is where the paper or the reach ends, and art past it is blocked. Every job is handed to
the engine on one A3 landscape page with the drawing's top-left corner at its own, so portrait and small pages plot where
the preview shows them (the engine would otherwise turn or clip them).

**Margin from the home edges** (in the same panel) moves every plot, tiled or not, in from the paper's top and left
edges. Like the paper it is one setting for the plotter; the default is 0. (The X and Y margins under **Settings,
Machine** are different: they are what the head cannot reach at the far ends.)

The preview draws the multi-pen and start marks shifted by the pen offset, where they will be inked.

**Show start/end**, above the preview, puts a green dot where the first stroke starts and a smaller red dot where the
last one ends, so both show when they are the same point. The start mark is not counted.

## Start mark

Some pens dry at the tip while you swap or adjust them, so the first lines come out blank. In the **Start mark** panel
(under Layout), press **Add start mark** and drag the spiral in the preview onto a piece of scrap. From then on every plot
begins with that spiral, in the same job, so the pen goes straight from it to the drawing. **Turns** and **Size** (diameter,
mm; 5 and 10 to start) shape it. There is one for the plotter; **remove mark** turns it off. It is a fixed spot: the paper
margin does not move it, the pen offset does (as it does the drawing), and it may sit off the paper. A resumed plot does not repeat it.

## Ink on the bed
Everything the pen draws shows in **orange** on the preview as it is plotted: the art, the start mark and the multi-pen
marks. It stays there, whatever drawing is selected, so you can see how far a plot has got, what is already on the paper
and where the start mark can go (it warns if the mark is over ink, but lets you). Ink is forgotten only when you say the
paper under it changed: **New sheet**, under the preview, forgets what lies on the paper (and starts a multi-pen sheet
over); **New scrap** forgets what lies off it. Each appears when there is something for it to forget.

The trace is what was sent to the board, which can run a little ahead of the pen. Art in or near orange is shown in
purple in the preview; the file is not changed.

## Multi-pen plot
For multi-pen pieces the pen tip sits at a slightly different place for each pen, so layers drawn with different pens
land a little apart. A multi-pen plot measures that and shifts the plot's coordinates to cancel it. Tolerance is about
1 mm; the method is by eye, so expect nothing finer.

Open the arrow beside **Plot** and choose **Multi-pen plot** (a drawing remembers this), then press the button, which
now reads **Multi-pen plot**. The arrow only chooses; the button acts. The Status panel then shows one step at a time:

1. **Place the calibration gauge**, the blue box on the preview: anywhere the pen reaches, on or off the paper.
2. **Name the pen in the holder** (pick a saved one or type a new one; up to three per drawing).
3. **Plot** a layer. Before the layer (and after the start mark) the pen draws the top and left halves of a small square, to get
   the ink flowing, and then the top and left arms of an 8 mm cross, in the gauge. This *mark* is drawn once each time a pen is clamped. You can also draw a spare while the pen is still in.
4. **Swap pen**, change the pen and name it. The head hovers over the mark while you nudge it over the center.
5. **Draw the other half**, or accept the position without drawing. If the halves are off, tap the way the new one
   missed; with a spare mark it draws again, without one the correction is taken unchecked. **Undo** restores the
   previous offset until the next plot.
6. Plot the next layer, or start a **new sheet**. Any layer and pen may come next. The page keeps the quickest route at
   hand for reversing the order each time: the pen still in the holder brings up the layer it last drew. If you have
   changed or removed the pen yourself, say so with **A different pen is in the holder**.

Only ink and taking a pen out cannot be undone; **Leave multi-pen** is there at every step. The preview draws the marks
as their real lines, and they stay where they were drawn when you move the gauge; **New sheet** or **New scrap** (see
[Ink on the bed](#ink-on-the-bed)) forgets them when the paper under them has changed. The step is saved, so a reload or a restart resumes it (press Home
first after a restart). One connection is held while nudging and let go before a plot or Home and after 5 idle minutes.
Times are logged to `swap.log` in the state folder.

**Which way is positive.** X counts to the preview's right and Y down it. If you stand somewhere that makes this awkward,
tick **Invert x** or **Invert y coordinate for pen swap** under **Settings, Pen swap**. With the home corner at your near
right, inverting only X gives positive X to your right and positive Y away from you. The settings change how the arrows
and offsets read, not what is plotted.

While hovering, the pen is held about 2 mm above its down height (how far that is above the paper depends on how
the pen is clamped). Pen up, Plot and Home raise it first.

## Notifications
The gear in the top bar opens **Settings**. Its top part, **Machine**, holds the speeds and pen-lift values (below). The rest is a webhook address and toggles for the events. The page does not know what
receives it; it posts JSON.

| Event | Default | Sent when |
|---|---|---|
| `complete` | on | A layer or plot finished: "drawing.svg, layer 1 is done (plot time 4:05)." |
| `failed` | on | The engine failed, the plotter stopped sending (20 s), the USB device reset or vanished, or a pause did not complete. Once per job. Cancel by you sends nothing. |
| `homing` | off | Homing failed. |
| `milestone` | off | A plot reaches 25, 50 and 75 %. |
| `test` | always | The **Send test** button. |

Body (JSON): `event`, `title`, `message`, `source` (`plotmaster`), `link` (the **Page address** from Settings, if set), plus `file`,
`layer`, `plot_seconds`, `estimate_seconds`, `percent` where they apply. Sends run in a thread with a 5 s
timeout and never delay a plot; the last result shows in Settings and each send is logged to `notify.log` (without the
address).

**Page address** in the same place is the address you open Plotmaster at, so a tapped notification can open it. (The older
`PLOTMASTER_URL` variable is still used until you save one.)

The webhook address is stored in `settings.json` in the config folder, mode 600, and the API only returns it masked (the last four
characters of the id). It is a credential: anyone with the page can replace it but not read it.

**Home Assistant.** Create a webhook automation (a random id), then paste `http://<ha>:8123/api/webhook/<id>` into
Settings. Example that forwards to a notify service (adapt it; the notify service name and the options are Home Assistant's):
```yaml
- id: plotmaster_notifications
  alias: Plotmaster notifications
  triggers:
  - trigger: webhook
    webhook_id: PUT-A-LONG-RANDOM-ID-HERE
    allowed_methods: [POST]
    local_only: true
  actions:
  - action: notify.mobile_app_your_phone
    data:
      title: "{{ trigger.json.title | default('Plotmaster') }}"
      message: "{{ trigger.json.message | default('') }}"
      data:
        clickAction: "{{ trigger.json.link | default('/') }}"
        group: plotmaster
        channel: "{{ 'Plotmaster problems' if trigger.json.event in ['failed', 'homing'] else 'Plotmaster' }}"
  mode: queued
```
Home Assistant answers 200 even for an unknown webhook id, so **Send test** only proves the address is reachable;
the push on your phone proves the rest. Do not test during a Home Assistant config reload. The page cannot report its
own death or a power loss; poll `/api/status` from Home Assistant for that if it matters.

## How it works
- **Server:** `server/server.py`, a threaded standard-library HTTP server (no framework). The page is one file,
  `web/index.html`, read at start (so changing it needs a restart), and it polls `/api/status` every 1.5 s.
- **Jobs:** to plot a layer, the server writes a copy of the SVG with the other layers hidden, shifted by the pen's
  offset, with the multi-pen mark and the start mark drawn first when there are any. The engine is run on that copy:
  `idrawcli job.svg -o job.svg -f settings`. `-o` saves the progress in the job file so **Resume** (`-m res_plot`) can
  continue; **Pause** is SIGINT to the engine.
- **Progress:** `tools/plotrun.py` wraps the engine's `main()` and counts the length of every `G1G91X..Y..` move written to
  the serial port. A first, simulated run (`--fake`, the port is never opened) gives the job's total length; the real run
  gives the length sent so far; the bar is their ratio. Moves are counted when sent, so the bar can run slightly ahead of
  the pen. On the author's machine the simulated and real totals agreed exactly (15,728.92 mm over 16,133 lines).
- **Time estimates:** `tools/plotrun.py` also adds up what the commands sent to the board should take: pen-down and
  pen-up travel (length / feed rate), pen lifting (height change / pen rate, plus dwells) and the number of moves.
  For each layer of a selected file a background thread does a simulated run (the port is never opened; only while the
  plotter is idle) and caches those figures in `estimates.json`, keyed by file, layer and machine settings.
  `server/timing.py` multiplies each figure by a factor (seconds per move for the last). The factors start at 1, 1, 1
  and 0 and are refit from roughly one-minute windows of every real plot, kept in `timing.jsonl`, so the estimates come
  to fit your machine without any tuning. **Time left** is the model's figure for the rest of the plot, scaled by how
  this plot has run so far compared with the model (a pause does not reset this). Acceleration is not modeled directly,
  so after changing `accel` the factors take a few plots to follow.
- **No wait at Plot or Resume:** each layer of the drawing on the page is simulated in the background as soon as it is
  loaded (and again after a layout or machine-settings change). At **Plot**, the start mark, the multi-pen mark, the
  pen offset and the travel between them are added to those figures by arithmetic; at **Resume**, what was already sent
  is taken off. A plot started before the simulation is done waits for it.
- **Failure detection:** a thread checks every 5 s while a plot runs: the serial device node changing (a USB reset) or
  disappearing, no moves sent for 20 s, or a pause not finishing in 20 s. It warns (a red bar, an "Error" state, a
  notification); it never kills the plot. You decide with **Cancel**.
- **Opening the serial port resets the board.** That is why Plotmaster runs the engine as a child process per action and
  tracks position itself.
- **Do not run `idrawcli`, previews or anything else that opens the port while a plot is running.** Doing so reset the
  board mid-plot on the author's machine and stopped it. Plotmaster's own previews (`/api/preview`, estimates) never touch
  the port, and estimates wait for idle.

## API
JSON over HTTP; `POST` bodies are JSON. Errors are `409` with `{"ok": false, "message": ...}`.

| Method and path | Purpose |
|---|---|
| `GET /` , `/logo.svg` | The page, the logo |
| `GET /api/status` | State: `busy` (`home`, `plot`, `abort`, `penup`, `swap` or null), `homed`, `paused`, `pausing`, `msg`, `job`, `progress`, `eta`, `plot_time`, `est_total`, `alert`, `pos`, `port` |
| `GET /api/files` | Drawings, newest first: `name`, `mtime`, `size`, `layers` |
| `GET /api/layers?file=` | Layers with `bounds`, `ok`, `why`, `offset`; page size; the reach limits |
| `GET /api/estimate?file=` | Per layer: `status` (`queued`, `calculating`, `done`, `error`), `seconds`, lengths, lifts |
| `POST /api/layout` `{file, rows, cols, copies, margin, gap, rotate, optimize}` or `{file, reset: true}` | Save a drawing's layout |
| `POST /api/settings/vpype` `{vpype_path?, pipeline?}` | Try vpype |
| `GET /api/ends?file=&layer=` | Where the first stroke starts and the last one ends, in preview mm (no `layer`: the whole drawing) |
| `GET /api/swap?file=`, `POST /api/swap` `{file, action}` | The multi-pen step, pens, gauge and marks; `action`: `enter`, `leave`, `box`, `accept_gauge`, `holder`, `swap`, `pulled`, `picked`, `nudge`, `draw_new`, `accept`, `correct`, `undo`, ... |
| `POST /api/ink` `{file, action}` | Forget ink: `new_sheet` (on the drawing's paper) or `new_scrap` (off it); `ink` in `/api/status` counts the segments |
| `GET /api/ink?gen=&since=` | The drawn segments, `[x1, y1, x2, y2]` in page mm; only those after `since` while `gen` is current |
| `GET /api/preview?file=&layer=` | The layer as it will plot (shifted) as SVG |
| `GET /api/settings` | Notification and machine settings (address masked; each machine value with its file value and range) |
| `POST /api/home`, `/api/penup`, `/api/pause`, `/api/resume`, `/api/abort` | Machine actions |
| `POST /api/plot` `{file, layer, multi?, mark?}` | Plot a layer (needs Home; refused if blocked or busy); `multi` is a multi-pen step, `mark` draws its mark first |
| `POST /api/reg/start` `{x, y}`, `{turns, size}` or `{remove: true}` | Place, shape or remove the start mark |
| `POST /api/reg/offset` `{file, layer, x, y}` | Save the pen offset |
| `POST /api/settings` `{url?, clear_url?, page_url?, events?, machine?, machine_reset?}` | Save the webhook address, toggles and machine values (`machine`: name to number; refused with 409 while a plot is running or paused, or if out of range) |
| `POST /api/settings/test` | Send a test message |

## Files and data
Source (this folder): `server/server.py` (with `layout.py` for tiling and `swap.py` for multi-pen and `timing.py` for time estimates), `web/index.html` and `web/plotmaster.svg`, `tools/` (`plotrun.py`,
`regmove.py`, `penhelper.py`, `fakeboard.py`, `patch_engine.py`), `config/`, `deploy/` (systemd unit, env example, Samba share), `install.sh`, `tests/`.

Your files follow the XDG folders:

| Folder | Holds | If deleted |
|---|---|---|
| `~/.config/plotmaster/` | `plotmaster.env`, the two engine settings files, `settings.json` (webhook and values saved on the page, mode 600) | settings are lost |
| `~/.local/state/plotmaster/` | `jobs/` (the current job, needed to resume), `registration.json` (start mark and pen offset), `ink.json` (what has been drawn), `swap.json` (multi-pen: pens, gauge, marks, step), `layouts.json` (tiling per drawing), `plots.log`, `timing.jsonl` (observed plot timing), `notify.log` | alignment, layouts and history are lost |
| `~/.cache/plotmaster/` | `estimates.json`, `prepared/` (tiled and optimized copies), generated `engine-*.py` | rebuilt as needed |
| `~/.local/share/plotmaster/` | the engine environment (and vpype) | run `install.sh --engine` again |

Drawings stay where they are; Plotmaster never writes to the drawings folder.

## Tests
`python3 tests/sandbox_test.py` (needs `lxml`; run it with the engine's Python or any Python that has it). `python3 tests/patch_test.py` tests the
engine patch script against stand-in files, and `python3 tests/timing_test.py` the time model. The first starts the
real server against stand-in engine and vpype scripts and a fake webhook receiver and checks: limits and shifted
bounds, the pen offset, the start mark, the multi-pen steps (cancel and restart included), estimates, and every notification event including an unattended stall (takes about 45 s). It does not test real
motion, the engine, or the page in a browser.

On a machine with a real serial device (such as the Pi), the helpers also run against the real engine with a simulated
board: `python tools/regmove.py --fake 50 30 20 10` prints the net move it would send. (The engine looks for a serial
device before the simulation takes over, so `--fake` fails on a machine with none.)

## Troubleshooting
- **"could not connect" / "no DrawCore candidates":** the board is not on USB, the user is not in `dialout`, or the engine
  fixes are missing: `python tools/patch_engine.py --check`.
- **The page says "Not homed" after a restart:** the server forgets the head position when it restarts; press Home.
- **A plot stalls and a red bar appears:** check the cable and power (a USB reset shows as "the USB connection was
  reset"), press Cancel, Home, and plot again; use Cancel rather than waiting.
- **Pushes arrive late on Android:** the receiver, not Plotmaster; set the push to high priority and no time-to-live
  (Doze holds normal pushes).
- **Port 80 refused:** run as a user without `CAP_NET_BIND_SERVICE`: set `PLOTMASTER_PORT=8080` or use the unit.
- Logs: `journalctl -u plotmaster`.

## Security
(The vpype commands can be edited on the page and can read and write files as the service user.)
There is **no authentication and no TLS**. Anyone who can open the page can home and move the plotter, change the
webhook address and see your file names. Keep it on a LAN you trust; do not expose it to the internet; put a
reverse proxy with authentication in front of it if you must. The webhook address is never sent back to the browser in
full, but treat it as a password.

## What is not verified
- Models other than the iDrawHome A3 (the shipped limits and the 295 mm homing fix are that machine's).
- The pen's reach at the left, top and bottom edges (only the right edge was measured, with a pen).
- Multi-pen alignment accuracy below about 1 mm; the engine's step resolution was not measured.
- The time model on drawings with very long pen-up travel; it learns from your own plots, and has not yet been
  watched over many of them.
- Whether a service restart in the middle of a plot kills it (it is assumed to: the plot is a child of the service).
- The page in a browser other than the author's; it uses CSS `@property`, which needs a current Chrome, Edge, Safari or
  Firefox.
- The cause of one mid-plot stop (a CLI preview run during a plot; a power dip is the unproven alternative).

## Credits
Engine: the iDraw / DrawCore command-line tool and API by the plotter's maker (not included). Plotmaster is an
independent front end; it is not affiliated with the maker.

## License
[MIT](LICENSE). The maker's engine is not part of this project and has its own licenses (see [Get the engine](#get-the-engine)). See also [CONTRIBUTING](CONTRIBUTING.md) and the [changelog](CHANGELOG.md).
