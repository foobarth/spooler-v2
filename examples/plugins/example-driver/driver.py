"""An example printer driver plugin (#183 slice 2).

The plugin declares `[driver]` in plugin.toml and registers a factory during
`setup(core)`. The factory receives one config dict (id, name, ip,
mainboard_id, access_code) and returns a driver object:

- `connect(host)` opens the transport, reports `host.connected()` and sends
  canonical snapshots with `await host.update(snapshot)`;
- `close()` releases the transport;
- semantic operations (`set_light`, `pause`, ...) return True or raise a
  driver error with a readable message.

The core owns the connection lifecycle, retries, watchdog, state machine,
accounting, history and browser broadcasts. This example simulates a printer
that is always idle and can switch its light. Copy the directory into
`DATA_DIR/plugins/example-driver/` and restart Spooler, then add a printer of
type "example".
"""

import asyncio
from typing import Any


class ExampleDriver:
    # Optional descriptor metadata (read by the registry and the type-list API).
    label = "Example - simulated printer"
    limits = {"nozzle": {"max": 300, "assumed": True}}
    controls_verified = True
    estimated_filament = False
    tray_slots = 0
    silence_timeout_s = 30
    access_code_label = "Access code"
    access_code_hint = "Access code"
    access_code_required = True
    model_hints = ("example",)

    def __init__(self, config):
        self.config = dict(config)
        self.host: Any = None
        self.ready = asyncio.Event()
        self._stop = None
        self.light = False

    async def connect(self, host=None):
        if host is not None:
            self.host = host
        self._stop = asyncio.Event()
        self.ready.clear()
        self.host.connected()
        await self.host.update({
            "state": "idle",
            "temps": {"nozzle": 21.0, "bed": 20.0},
            "print": {"filename": None},
        })
        self.ready.set()
        await self._stop.wait()

    async def close(self):
        if self._stop is not None:
            self._stop.set()
        self.ready.clear()

    async def set_light(self, on):
        self.light = bool(on)
        return True

    async def pause(self):
        return True


def setup(core):
    core.drivers.register(ExampleDriver)
