"""Cachivache's desktop shell for GNOME: one app that starts speech to text,
the brain and the voice client, and a top bar (tray) icon to control them.

Pure logic (state, config, menu) imports with the standard library only, so
it is tested under any Python. The GNOME parts (tray over D-Bus, window) need
the system Python's PyGObject and are imported only by `app.py`.
"""

APP_ID = "io.github.sergiopesch.Cachivache"
