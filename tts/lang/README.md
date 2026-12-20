The TTS images copy this folder to `/usr/local/share/aibridge`. `gpu-host/run_services.sh` (with `BUILD=1`) puts the language module and its
packs (`aibridge/locales/README.md`) here before it builds them; they are not tracked. Before a `docker build` by hand, copy
`aibridge/aibridge_lang.py` and `aibridge/locales/` here. Without them a service still runs, and takes every text that is not Cyrillic for English.
