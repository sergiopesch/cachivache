"""Stand-ins for Cachivache's parts in tests.

fake_service.py server PORT     listen on a loopback port until stopped
fake_service.py client          print the voice client's lines, then wait
"""

import os
import signal
import socket
import sys
import time

if sys.argv[1] == "server":
    s = socket.socket()
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    time.sleep(0.3)  # not ready at once, like the real brain
    s.bind(("127.0.0.1", int(sys.argv[2])))
    s.listen()
    while True:
        conn, _ = s.accept()
        conn.close()
else:
    signal.signal(signal.SIGINT, lambda *_: sys.exit(0))

    def err(line):
        print(line, file=sys.stderr, flush=True)

    if sys.argv[1] == "client-stop":
        err("Listening… let go (or press Super+T again) to send.")
        for line in ("heard: PRIVATE_FIXTURE", "stopped: Esc pressed twice"):
            if os.getenv("CACHIVACHE_ORDERED_OUTPUT") == "1":
                err("@cachivache-output " + line)
            else:
                print(line, flush=True)
        err("✓ done (0.5 s)")
        err("Ready. Hold Super+T to talk again.")
        print("end", flush=True)
        signal.pause()
        sys.exit(0)

    err("Using the brain at ws://127.0.0.1:8792")
    err("Ready. Hold Super+T, say your request, let go. Super+Escape stops everything. Ctrl+C quits.")
    time.sleep(0.5)
    err("Listening… let go (or press Super+T again) to send.")
    time.sleep(0.3)
    print("heard: open firefox please", flush=True)
    time.sleep(0.2)
    err("✓ done (0.8 s)")
    err("Ready. Hold Super+T to talk again.")
    while True:
        time.sleep(1)
