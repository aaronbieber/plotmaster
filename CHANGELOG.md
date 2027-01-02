# Changelog

## Unreleased
First public version: web page and service for home, plot, pause, resume and cancel; layers; tiling; optional vpype;
pen alignment; start mark; time estimates; webhook notifications.
Machine settings are locked, with the reason shown, while the plotter is busy or paused.
`PLOTMASTER_DRAWINGS_HINT` is gone: the page shows the drawings folder itself.
The page address sent with notifications is set in Settings; `PLOTMASTER_URL` is only a fallback.
Super B (13 x 19 in) paper size. A sheet bigger than the pen's reach is shown whole in the preview.
Multi-pen plot (Plot's arrow): guided steps in the Status panel (formerly State), with a calibration gauge on the preview, a mark drawn with each pen as part of its plot, nudging over one held connection, and undo. It replaces the manual Pen swap panel.
The preview draws in orange what is on the paper, as it is plotted; it stays until **New sheet** or **New scrap**; these replace
multi-pen's Clear marks.
Time estimates are learned from real plots and the time left adjusts to the plot under way; the
`PLOTMASTER_SEC_PER_*` and `PLOTMASTER_REF_SPEED_PENDOWN` settings are gone.
Drawings are moved in from the home edges when loaded, to leave room for pen offsets. The text under the preview is now a
legend, which tells the machine's limit (dashed red) from what is off the paper (striped).
Settings shows a loading indicator, or what went wrong, instead of a half-filled form.
Multi-pen marks have a small square around them: each pen draws its half of it first, to get the ink flowing.
Drawings are measured when loaded, so Plot and Resume start without a measuring pause.
