# Cachivache on GNOME

The open C wraps around three bars and a dot. The app icon carries
the mark on an indigo tile. The [light](../../cachivache-light.svg)
and [dark](../../cachivache-dark.svg) wordmarks leave the tile out
and use outlined lettering so they need no fonts.

![Cachivache wordmarks, app icons and tray states on light and dark backgrounds](../../brand/desktop-preview.png)

## Tray states

The tray keeps one colour so GNOME can match the top bar. A dot inside
the C means ready. The pulse shows speech, the bolt means working and
the crossed microphone means muted. The power symbol covers starting
and off. The warning triangle signals an error. No state needs motion.

A second dot in the upper-right corner of the ready icon, or a dot in
that corner on any other state, means results are available. The six
`-results-symbolic` variants include the dot in the icon itself so it
also works in panels that ignore overlays.

## Export

Run `assets/linux/icons/export.sh` from the repository root with Inkscape
(tested with 1.4). The source SVGs live in `hicolor/scalable/apps`,
`hicolor/scalable/status` and `hicolor/symbolic/apps`. The links in
`hicolor/symbolic/status` point to the same twelve tray files that the
stock icon theme indexes in `scalable/status`.

The script exports eight app sizes from 16 to 512 px, both 1,024 px
wordmarks and the standalone desktop SVG set in
`clients/linux/desktop/icons/`. Edit the sources here and export again
to keep both packages in sync. The preview sheet is a separate image.
