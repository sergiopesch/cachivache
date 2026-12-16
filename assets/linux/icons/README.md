# Cachivache on GNOME

The open **C** curls around a pulse. Four marks carry the sound out to
the right, ending in a dot. The tray keeps just that dot while listening.
Speech brings up a waveform, then a bolt shows that a request is running.
A crossed microphone means muted, a power symbol means off or starting,
and a warning triangle asks for attention. All six states are static.

![App icons and tray states on light and dark bars, with enlarged symbols below](../../brand/desktop-preview.png)

The 128-unit app icon uses a folded mint (#53FFE2) to violet (#7750FA)
band with a four-unit lower edge. GNOME supplies the outer shadow.
The wordmarks use ink (#141B39) and iris (#5146DF) on light backgrounds,
and white (#F6F7FF) and mint (#56F0D6) on dark ones. Every letter is an
outline. The symbolic SVGs use one foreground colour on a 16-unit grid.
The tray files live in `scalable/status`, which the stock hicolor theme
indexes. The names in `symbolic/status` link to those same files for #166.

Run `assets/linux/icons/export.sh` from the repository root with Inkscape
(tested with 1.4). It writes eight transparent app sizes under `hicolor/`
and both 1,024-pixel-wide wordmarks under `assets/brand/`. The preview
is a separate contact sheet. Keep the SVGs as the source artwork.
