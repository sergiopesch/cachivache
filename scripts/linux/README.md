# Linux helpers: API keys in the keyring

Cachivache's API keys (OpenAI, Brave Search, ...) live in the desktop keyring
(GNOME Keyring, through the Secret Service), never in a file, the repo, a log
or the chat. The brain still reads keys from its environment (see
`src/freefall/config.py`); these helpers fill that environment from the
keyring for the brain process only.

- `keys.sh`: enter or replace the keys. Opens a small window per key
  (zenity); leave a box empty to keep the saved key. In a terminal with no
  display it asks there with hidden input. Install the launcher once so it
  shows in the app grid as "Cachivache keys":
  `sed "s|@KEYS_SH@|$PWD/scripts/linux/keys.sh|" scripts/linux/cachivache-keys.desktop.in > ~/.local/share/applications/cachivache-keys.desktop`
- `with-keys.sh CMD...`: run CMD (the brain) with the saved keys in its
  environment. A key already in the environment wins, so CI and one-off
  overrides work. Prints only which key names it loaded.
- `secret.py`: the keyring access both use (libsecret via the system
  Python's PyGObject; no `secret-tool` needed). Items carry
  `service=io.github.sergiopesch.Cachivache` and `account=<ENV NAME>`, so
  nothing else in the keyring is touched.

Only a brain started through `with-keys.sh` gets the keys (the AppImage's
`AppRun` does not use it yet).

Agents never read these keys. On the shared machine, start your brain with
`CACHIVACHE_NO_KEYRING=1` (or without the wrapper) so only your own
environment keys are used. Testing uses a throwaway name such as
`CACHIVACHE_SELFTEST_KEY` and clears it afterwards. `zenity` is needed for
the window; from the app grid without it, the launcher shows an error.

## Spotify

For Spotify Web API sign-in, enter the **Client ID** from the Spotify
developer dashboard in Cachivache keys. Leave this field empty to keep
the saved value or skip setup. Never enter a client secret here. The
launcher loads the ID as `SPOTIFY_CLIENT_ID`. Saving it does not grant
access to a Spotify account or start playback.

### Sign-in (once)

`spotify-signin.py` (desktop entry "Cachivache Spotify sign-in", from
`cachivache-spotify.desktop.in`) signs in with OAuth Authorization Code and
PKCE, so no client secret is needed. It opens Spotify's consent page in the
browser, waits two minutes for one answer on `http://127.0.0.1:8796/callback`
(loopback only; register that exact redirect URI in the dashboard), and
saves the refresh token in the keyring as `SPOTIFY_REFRESH_TOKEN`. Scopes:
playback state and control, currently playing, and `user-read-private` only
to report whether the account has Premium. Tokens are never printed, logged
or written to a file. `--status` says whether a sign-in is saved;
`--sign-out` removes it.
