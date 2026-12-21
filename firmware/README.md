# firmware

ESP32 sketch (Arduino framework, PlatformIO). Owner: Member 4 (hardware/dashboard).

| Folder | What |
|---|---|
| `bringup/` | six bring-up programs, one part at a time (prompt 4A): `docs/member4/4A_stocktake_bringup.md` |
| `aqua_node/` | node-01 firmware with the flash offline buffer (prompt 4B): `docs/member4/4B_firmware.md` |

```bash
cd firmware/aqua_node && cp include/secrets.h.example include/secrets.h && pio run
```

Fill in `include/secrets.h` (Wi-Fi, server URL, `NODE01_KEY`) on your own machine only.
Keep `secrets.h` out of Git: it is in `.gitignore`. Never paste it into a chat.
