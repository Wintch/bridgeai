# GPU models: one table per service (power, tuning, VRAM, timings, energy)

The single place that says, for every GPU service the gate can start, which model files it runs, at which power cap, with
which NVIDIA tuning, how much VRAM the gate reserves against what was measured, how long a job takes cold and warm, and
what it costs in energy. Every number carries a source key (section 9) and a date. A cell that says **not measured** is an
open measurement, not a zero. Nothing here is a promise: when a number is replaced, replace its source with it.

This file is checked against the code by `gpu-host/models_tuning_selftest.py` (run by `aibridge/ops/run_selftests.sh`).
It fails when a service of `gate/gate.py` `SERVICES` has no row or section, when a cap here differs from
`power_profiles.conf`, when a model file of `imggen` (`TIERS`), `vidgen` (`MODEL`) or `vidpost` is missing, or when the text the agent
reads (`aibridge/gateway.py` `MEDIA_MODELS`) is not quoted in section 6. So changing a model, a cap or a catalog line means
changing this file in the same commit.

Conventions:

- **Cap** is the GPU power limit in watts that the gate sets while the service runs and restores afterwards
  (`power_profiles.conf`, section for the card's name). A service with no value leaves the limit alone.
- **Cold** is the first job after the service slept (container start, ComfyUI start, weights read from disk or RAM). **Warm** is a job
  while the model is loaded. A time says which one and at which cap, or that the cap was not recorded.
- **Wh gross** is average watts x seconds. **Wh net** is the integrated energy minus a resting draw of 18 W x wall time (the method
  of the bench recorder, S2). Compare models with net, cost a job with gross. Never mix them in one comparison.
- **Status** is one of `measured`, `partly measured`, `to measure` or `evaluated, not installed`. What is still open is listed in section 8.

## 1. Scope

Reference card: RTX 3060 Ti (Ampere GA104), 8 GB, 32 GB system RAM, 12 CPU threads, Debian 13. Other cards appear in section 3.1
(the ones `power_profiles.conf` has a section for) and in the `llm` comparisons. Resolve is an external gate service (not a
container) with its own row and section; EffectCraft, which the gate does not start, is in section 7.

## 2. Platform, shared by every service

The configuration of the host the numbers come from, read on 2026-11-17 (source S8) unless another source is named.

| Item | State | Source |
|---|---|---|
| Driver | NVIDIA 595.112.07 (security update from 595.71.05; the numbers measured before it are on 595.71.05 and the A/B in S13 shows no change), persistence mode on, 8192 MiB | S8, S13 |
| Card power limits | minimum 100 W, default 240 W, maximum 250 W. At rest the gate restores the limit it found before the first start, so a card nobody has touched rests at 240 W | S8, S7 |
| Driver patches | local DKMS patches for display output only. None touches compute or power | S7 |
| gpu-unlock | on: `gpu_unlock.targets=all` on the kernel command line, module parameter reads `all`, package `gpu-unlock-dkms` 2.0.0 built per kernel. Effects and A/B in section 5 | S8, S3 |
| Kernel | 6.12. After a kernel update the DKMS module must exist for the new kernel before the next reboot (`dkms status`), or the card boots stock | S8, S3 |
| Clocks at 130 W | about 1320-1455 MHz under load (maximum 2115 MHz), throttle reason "software power cap", 57-59 C. Clocks were never pinned | S7 |
| CPU governor | `powersave` on all 12 threads with amd-pstate-epp, energy preference `performance`, boost on. No A/B of the governor `performance` (H3 streams 16-21 GB through RAM per job, so it may matter) | S8, S7 |
| `PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True` | set only in the `vidgen` image. `imggen` and `vidpost` do not set it. ComfyUI also adds `cudaMallocAsync` to this variable by default, so the allocator actually in effect is not confirmed. No A/B | S1, S7 |
| ComfyUI dynamic VRAM | on by default in every ComfyUI-based service (no flag turns it off). A ComfyUI or torch upgrade can change it silently | S7 |
| `--fast` (fp16 accumulation, autotune) | not passed by any service. Never A/B tested | S1, S7 |
| ComfyUI flags used by imggen, vidgen, vidpost | `--disable-metadata --disable-all-custom-nodes --disable-partner-nodes --cache-classic` | S1 |

Three energy sources exist and they must not be mixed: the bench recorder (GPU power sampled every 0.5 s, net and gross, per job),
the gate's own usage ledger (GPU power every 10 s split between services, gross, and it includes the idle wait before a service
stops: about 95% of an image job's ledger energy is that wait, so it is not a job energy), and old sweeps with the method written
beside them. The ledger stays on the GPU host.

## 3. Services at a glance

One row per service in `gate/gate.py` `SERVICES`. `Cap` is the production power cap (watts) from `power_profiles.conf` for the
RTX 3060 Ti section, or `none` when the service has no profile (it then runs at whatever limit is set: 240 W at rest). `VRAM declared`
and `Ready budget` are what the gate uses to admit a start.

| Service | Port | Cap (W) | Cap set by | VRAM declared (MB) | Ready budget (s) | VRAM peak measured | Status |
|---|---|---|---|---|---|---|---|
| `upscaler` | 8600 | 100 | gate profile | 380 | 30 | 755 MiB card use for a 640x360 x4 (327 MiB over rest) (S11); 1.4 GB general-x4v3 on video frames, 5.4 GB x4plus (S2) | measured |
| `transcoder` | 8610 | 100 | gate profile | 300 | 30 | 624 MiB card use (197 MiB over rest) (S11) | measured |
| `stt` | 8620 | 100 | gate profile | 1540 | 40 | 1767 MiB card use (1339 MiB over rest) (S11) | measured |
| `llm` | 8630 | 130 | gate profile | 5200 | 60 | 5.1 GB documented, not a sampled peak | measured |
| `tts` | 8640 | none | CPU service, no GPU | 0 | 20 | 0 (CPU) | to measure |
| `tts-hq` | 8650 | 130 | gate profile | 5300 | 90 | 4613-5033 MiB card use (up to 4606 MiB over rest) (S11) | measured |
| `imggen` | 8660 | 130 | gate profile | 6500 | 150 | 7.5-7.8 GiB card use (S7, S12) | measured |
| `vidgen` | 8670 | 130 | gate profile | 7000 | 360 | 7.58-7.81 GiB; RAM 10.5-11.4 GB without pinned memory (2026-12-01), 18-26 GB with it (S7, S12) | measured |
| `vidpost` | 8680 | 100 | gate profile | 2500 | 150 | 1317 MiB card use for a 5 s 832x480 clip, both steps (S11); 1.3-2.2 GB (S2, S7) | measured |
| `mosher` | 8690 | none | CPU service, no GPU | 0 | 30 | 0 (CPU) | measured |
| `resolve` | 8695 | none | external service, no profile yet | 2500 | 120 | provisional 2500 MB need, not measured | to measure |

When several services run together the highest cap among them applies, and when the last one stops the gate restores the limit it
found. A GPU service with no profile (`resolve`) and anything started outside the gate (Blender, manual tests, a person's own Resolve
session) run at the limit in force, normally 240 W.

### 3.1 Other cards in `power_profiles.conf`

| Card section | Service | Cap (W) | Source |
|---|---|---|---|
| `GTX 1070 Ti` | `llm` | 100 | S9: Pascal sweep 2026-10-09, Gemma turn 100 W 16.7 s / 0.46 Wh, 180 W 14.5 s / 0.66 Wh |

### 3.2 By what they make

The same models grouped by what comes out, for choosing one. Times are warm, through the gate on the RTX 3060 Ti at the production cap,
unless the row says otherwise; section 4 has the details and sources. "Role" says which service runs the model, if any.

**Text (and pictures read by the text model)**

| Model | Card | Measured | Licence | Role |
|---|---|---|---|---|
| Gemma 4 E4B Q4_0 + vision | RTX 3060 Ti; GTX 1070 Ti | 3060 Ti: prompt 2870-3070 tok/s, 75-79 tok/s written, a Hermes turn 5.7 s at 130 W (before the gate). 1070 Ti: a turn 16.7 s at 100 W | Apache-2.0 | `llm`, the default model; to re-measure through the gate |
| Qwen3.5-4B Q4_K_M | GTX 1660 SUPER | prompt 211-220 tok/s at 14k, 53-70 tok/s written, a Hermes compaction 170 s | Apache-2.0 | `llm` on a 6 GB card (`LLM_MODEL`) |

**Sound**

| Model | Makes | Measured | Licence | Role |
|---|---|---|---|---|
| Whisper large-v3-turbo int8 | text from speech (es, ru, en) | a 12 s voice note 0.7 s (median in use); 161 s of audio in 2.5 s | MIT | `stt` |
| Chatterbox Multilingual fp32 | speech in a chosen voice | about 65 s of speech in 40.2 s at 130 W; ready 35 s after the wake (section 4, `tts-hq`) | MIT | `tts-hq`, the default engine |
| Kokoro | natural speech | not measured | Apache-2.0 | `tts-hq` with `TTS_HQ_ENGINE=kokoro` |
| Piper | speech, quick (CPU) | 2.6 s for 88 characters on a different machine's CPU | MIT (voices vary) | `tts`; to measure on the reference host |
| MiniMax H3 (with the video) | the clip's sound, made with the picture | part of the video time below | MiniMax H3 Community | `vidgen` |

**Pictures**

| Model | Mode | Measured | Licence | Role |
|---|---|---|---|---|
| SDXL-Lightning 4 steps | quick (the gateway's default) | 1024x1024 2.25-2.7 s; about 15 s when the service first has to swap from another tier's model (2026-12-01) | OpenRAIL++ (use restrictions) | `imggen fast` |
| FLUX.2 klein 4B | follows the request and the style; edits a photo (`--ref`) | 1024x1024 6.5 s, 19 s cold | Apache-2.0 | `imggen better` |
| Z-Image Turbo bf16 | the most realistic | 1024x1024 21.1 s; 832x1216 15.4-15.6 s in use (2026-12-01, n=13), 34 s for the first after an idle stop | Apache-2.0 | `imggen photo` |
| Real-ESRGAN general-x4v3 | bigger picture (x4) | a 640x360 photo 0.1 s at 100 W; x4 of a picture through the gateway, end to end, about 11 s | BSD-3 | `upscaler` |
| MiniMax H3-Image w4a8 | pictures with the video model's encoder | 52-94 s per picture | MiniMax H3 Community | evaluated, not installed (section 7) |

**Video**

| Model | Makes | Measured | Licence | Role |
|---|---|---|---|---|
| MiniMax H3 fl2va int8 + turbo LoRA | video with sound from text or a photo | 2 s: 94.8-97.9 s (2026-12-01, n=4, ComfyUI 0.46, torch 2.14 CUDA 13; RAM 10.5-11.4 GB without pinned memory); 209-213 s on the older stack. 5 s about 395-418 s (older stack, not re-measured) | MiniMax H3 Community | `vidgen` |
| RIFE v4.26 + Real-ESRGAN general-x4v3 | smoother (48 fps) and bigger video | a 5 s 832x480 clip, both steps, 59 s at 100 W; a 2 s clip to 48 fps 32.5 s | MIT, BSD-3 | `vidpost` |
| NVENC / SVT-AV1 (not a model) | the same video lighter | 20 s of 1080p: 2.5 s (NVENC), 7.3 s (AV1 on the CPU) | - | `transcoder` |
| Datamosh effect (not a model) | a glitch effect (CPU) | 2.7-3.0 s typical | - | `mosher` |
| Wan 2.2 14B I2V, Wan 2.2 TI2V-5B, SeedVR2 3B, ComfyUI-H3-FaceRefine | video without sound, premium upscale, face repair | section 7 | Apache-2.0 (Wan, SeedVR2) | evaluated, not installed |

## 4. Per service

### `imggen`

Text to image through ComfyUI inside the container, one job at a time, ComfyUI started on demand and stopped after 60 s idle.
Sizes: 1024x1024, 832x1216, 1216x832. `base` is an alias of `photo`.

| Tier | Model | Files | Steps | Sampler and CFG | Production cap | Status |
|---|---|---|---|---|---|---|
| `fast` | SDXL-Lightning 4-step | `sdxl_lightning_4step.safetensors` | 4 | euler, sgm_uniform, CFG 1 | 130 W | measured |
| `better` (default) | FLUX.2 klein 4B | `flux-2-klein-4b.safetensors`, `qwen_3_4b_fp4_flux2.safetensors`, `flux2-vae.safetensors` | 4 | distilled, CFG 1, empty negative | 130 W | measured |
| `photo` | Z-Image Turbo bf16 | `z_image_turbo_bf16.safetensors`, `qwen_3_4b_fp8_mixed.safetensors`, `ae.safetensors` | 8 | res_multistep, CFG 1, ModelSamplingAuraFlow shift 3.0 | 130 W | measured |

The gateway sends `fast` when the bot passes no `--quality` (since 2026-12-01, speed first; `better` was the default before). The
server itself still uses `better` (the "(default)" above) when a request names no tier.

| Field | Value |
|---|---|
| Model files | the files above; weights are read-only mounts, the tier list is closed (no model chosen by the caller) |
| Quantisation | `fast`: full SDXL checkpoint (one 6.9 GB file). `better`: klein unet unquantised bf16, text encoder `fp4` (nvfp4 is emulated on Ampere: it saves memory and costs speed). `photo`: unet bf16 (12.3 GB; the faster file on this card), text encoder fp8 weights (no hardware fp8 on Ampere) |
| Power | 130 W for every tier, set by the gate from `power_profiles.conf` (`imggen = 130`). Confirmed per tier by a sweep through the gate: 130 W has the lowest Wh per picture for `better` (100, 130, 160, 200 W), `photo` (same caps) and `fast` (100, 130 W), and it is faster than 100 W in all three (S12) |
| NVIDIA tuning | gpu-unlock on. Stock against unlocked at 130 W: SDXL 25 steps 16.0 s vs 12.3 s, Lightning 4 steps 2.67 s vs 2.20 s (little or none at 100 W); klein and Z-Image in the second A/B (all in section 5). No `expandable_segments`, no `--fast`, dynamic VRAM by default |
| Model-specific settings | `better --ref` adds a ReferenceLatent: one photo, at most 8 MiB and 40 Mpx. `photo` has no `--ref`. Prompt at most 800 characters. Alternative Z-Image files measured at 100 W, not in service: nvfp4 and int8_convrot (see timings) |
| VRAM | declared 6500 MB (the start threshold: free VRAM must be at least this). Measured peak 7.6 GiB (`fast`), 7.8 GiB (`better`), 7.5-7.8 GiB (`photo`) with dynamic loading. Container memory 16 GB with a 3 GB tmpfs against a Z-Image bf16 RAM peak of 10.8 GB: margin about 2 GB, not tested under load (S1, S7, S10) |
| Timings, `fast` | through the gate (S12): 2.65-2.67 s warm at 130 W, 3.3 s at 100 W. Earlier: warm 3.6 s median (n=13, in use, older 100 W setting; bench 3.5-4.5 s warm and 13.0 s cold at 100 W, S10); 2.20 s warm at 130 W unlocked and 2.78 s at 100 W unlocked (S3); first picture after idle 10.4 s at 100 W (S3); ComfyUI cold about 10 s; container wake adds 18-38 s (S7) |
| Timings, `better` | through the gate (S12): 9.3 s at 100 W, 6.95 s at 130 W, 6.4 s at 160 W, 6.2 s at 200 W, warm, n=5 each. Earlier: in use at 130 W (n=37): warm 7.1 s, ComfyUI cold 16.9 s, with container wake 27.5 s (n=8) and 37.8 s (n=3) (S5). Bench at 100 W: warm 9.5-10 s, cold 16.5 s (S10). Test instance at 130 W: warm 6.5 s, cold 19 s (S6). `--ref`: warm 12.0 s (n=10), cold 21.8-30.8 s, cap not recorded (S7) |
| Timings, `photo` | bf16 through the gate (S12): 26.1 s at 100 W, 21.1 s at 130 W, 20.3 s at 160 W, 19.5 s at 200 W, warm, n=5 (4 at 200 W). Earlier: bf16 at 100 W warm 18.0 s (another setup); nvfp4 21.0 s; int8_convrot 36-38 s (S7; S10 has int8 at 38 s warm, 43 s cold). Test instance at 130 W with the **int8** file: 27.5 s warm, 37 s cold (S6): not the file in service |
| Energy per job | through the gate, gross, 1024x1024 (S12): `fast` 0.071 Wh at 130 W, 0.078 at 100 W (about 14 pictures per Wh); `better` 0.244 / 0.226 / 0.248 / 0.285 Wh at 100 / 130 / 160 / 200 W (4.4 per Wh at 130 W); `photo` 0.643 / 0.607 / 0.663 / 0.740 Wh (1.65 per Wh at 130 W). Earlier, other methods: `fast` 0.08-0.09 Wh at 100 W (S10); `photo` bf16 0.487 Wh, nvfp4 0.566 Wh, int8 about 1.0-1.04 Wh at 100 W (S7, S10) |
| Sources | S1, S3, S4, S5, S6, S7, S10 |
| Status | measured through the gate, warm (S12). Open: klein `--ref`, cold starts, `expandable_segments` |

### `vidgen`

Text or picture to video with sound, MiniMax H3 through the stock ComfyUI nodes, one job at a time. The gate's ready budget is 360 s.

| Field | Value |
|---|---|
| Model files | `minimax_h3_fl2va_pruned_int8_convrot.safetensors` (unet, 21 GB), `qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors` (text encoder, 16 GB), `minimax_h3_video_vae_fp16.safetensors` (5.2 GB), `minimax_h3_audio_vae_fp32.safetensors` (0.6 GB), `minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors` (turbo LoRA, 2 GB) |
| Quantisation | unet int8_convrot, text encoder nvfp4 (emulated on Ampere), video VAE fp16, audio VAE fp32, LoRA bf16. The int8 text encoder and a 4-step LoRA were not tried (S2) |
| Power | 130 W from the gate (`vidgen = 130`): a 5 s clip took 562-579 s at 100 W and 395 s at 130 W; 250 W gave no further gain (S2, S7) |
| NVIDIA tuning | `PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True` (image environment), dynamic VRAM by default, no `--fast`. gpu-unlock was on for every H3 run (S7), but H3 was never compared against a stock boot: effect **not measured** |
| Model-specific settings | 8 steps with the turbo LoRA (20 without), sampler res_multistep, scheduler simple, no CFG, 24 fps. Frames snap to 17k+5: 2 s = 56, 3 s = 73, 5 s = 124, 8 s = 192, 10 s = 243. Sizes: 832x480 for 2, 3 and 5 s, 704x384 for 8 s, 608x352 for 10 s and for chained segments (5 or 10 s each). A chained segment anchors the last 5 frames of the previous one; clips longer than 10 s are chained |
| VRAM | declared 7000 MB; measured 7.58-7.81 GiB with dynamic loading. RAM: the service waits for 16000 MB free. With ComfyUI's pinned memory a job held 18-26 GB and left about 6 GB of a 32 GB host free; with `--disable-pinned-memory` (the default) the peak is 10.5-11.4 GB at the same speed (2 s: 96.2 s with, 94.8 and 96.4 s without). Container memory 16 GB (+8 GB swap, none used) (S1, S7, 2026-12-01) |
| Timings, warm, 130 W (production) | 2 s about 213 s, 3 s about 256 s, 5 s about 418 s, 8 s about 434 s, 10 s about 446 s; chained 15 s 706 s, 20 s about 946 s, 30 s about 1301 s. A cleaner 5 s figure from the bench is 395 s (about 395-421 s in use). Rough model: about 45 s fixed plus about 72 s per second of output at 832x480; the smaller sizes at 8 and 10 s are why those times are not linear. Waking the container adds only 12-20 s (S5, S7, S2) |
| Timings, other caps | 2 s clip (56 frames, 832x480) through the gate (S12): 294.6 s at 100 W, 209.3 s at 130 W, 190.5 s at 170 W (one valid job; the other had a thermal slowdown). Earlier: 5 s clip at 100 W 562-579 s (S2) |
| Energy per job | 5.2 s clip (124 frames) at 130 W: gross 13.72 Wh, net of 18 W idle 11.75 Wh (2.3 Wh per second of video). The gate ledger shows about 14.7 Wh per job gross, which includes queue and idle wait (S2, S7) |
| Energy, 2 s clip through the gate | 7.88 Wh at 100 W, **7.02 Wh at 130 W** (8.0 frames per Wh, 0.125 Wh per frame), 8.00 Wh at 170 W (one job): 130 W stays the cap (S12) |
| Sources | S1, S2, S5, S7, S12 |
| Status | measured through the gate on 2 s (S12). Open: gpu-unlock A/B; CPU governor; int8 text encoder |

### `vidpost`

2x upscale (Real-ESRGAN) and/or 2x frame rate (RIFE) for a short video, in ComfyUI pieces so RAM stays flat. At most 30 s, 1920 px a side.

| Field | Value |
|---|---|
| Model files | `realesr-general-x4v3.safetensors` (upscale), `rife_v4.26.safetensors` (interpolation, multiplier 2) |
| Quantisation | upscaler: general-x4v3 (the small compact network); the dtype ComfyUI uses for it and for RIFE was not recorded |
| Power | 100 W from the gate (`vidpost = 100`). RIFE gains almost nothing from watts (most of its time is video decode and encode): 11.0 s at 100 W vs 10.5 s at 130 W. ESRGAN 43.5 s vs 41.0 s (S2) |
| NVIDIA tuning | gpu-unlock effect on the upscaler: -7 to -11% for Real-ESRGAN x4plus measured through spandrel (S3); RIFE and general-x4v3 not measured. No `expandable_segments` in this image |
| Model-specific settings | upscale runs before RIFE; pieces of at most 8e7 output pixel-frames; 41 bytes per output pixel-frame of RAM on top of about 3.4 GB; the sound is put back and slowed with `slow=1` |
| VRAM | declared 2500 MB; measured RIFE 1.3 GB (up to 2.0), general-x4v3 1.4 GB (up to 2.2); RAM need 8000 MB (S1, S2, S7) |
| Timings | RIFE x2 on 120 frames of 720p: 11.0 s at 100 W, 10.5 s at 130 W. Real-ESRGAN general-x4v3 on 72 frames 960x540 to 1080p: 43.5 s at 100 W, 41.0 s at 130 W (0.60 s per frame at 100 W). A whole `enhance` of a 5 s 832x480 clip (2x size and 48 fps, 239 frames out) through the gate at 100 W: 59.2 s warm (n=3), ready 1 s after the wake (S11). (S2, S7, S11) |
| Energy per job | the whole 5 s `enhance` above: 1.281 Wh gross, 0.985 Wh net of 18 W, 77.7 W average: 187 frames out per Wh gross (S11). RIFE 0.16 Wh at 100 W, 0.18 Wh at 130 W. Real-ESRGAN general-x4v3 72 frames 0.60 Wh at 100 W, 0.65 Wh at 130 W; method: integrated minus 18 W (S2) |
| Sources | S1, S2, S3, S7 |
| Status | measured through the gate at 100 W (S11). Open: other caps (RIFE gains little from watts, S2) and a cold ComfyUI start |

### `upscaler`

Real-ESRGAN picture upscale over HTTP (`POST /upscale`, raw bytes in and out). The service is `upscaler/` at the repository root:
`server.py` and a `Dockerfile` that downloads the model files at build time (rebuild: `IMAGES.md`). Fixed 4x, JPEG output quality 92,
at most 16 Mpx and 64 MB in, one request at a time, and it never answers 429 (it queues). With `UPSCALE_TOKEN` set, a request needs
that bearer token. With it empty the service accepts every request from whoever reaches port 8600, and prints a warning when it
starts (`docker logs upscaler`). Set it in `host.env` (`run_services.sh create upscaler` passes it to the container) and register the
same value for the stacks with `python3 ops/gateways_host_service.py HOST upscale 8600 --token-stdin`, then `gateways_sync.py`.

| Field | Value |
|---|---|
| Model files | `realesr-general-x4v3` (the default, S7); `UPSCALE_MODEL=x4plus` selects `RealESRGAN_x4plus`, benched at 8x slower with the same look (S2) |
| Quantisation | fp16, tile 512 |
| Power | 100 W from the gate (`upscaler = 100`). The cap matters little: the model is mostly memory bound (S2) |
| NVIDIA tuning | gpu-unlock: -7% (FP32 with TF32) and -11% (FP16) on a 512 to 2048 px x4plus run at 200 W; the rest of the time is memory (S3) |
| Model-specific settings | scale 4 fixed; 16 Mpx and 64 MB limits above |
| VRAM | declared 380 MB: a 640x360 photo x4 peaks at 755 MiB of card use, 327 MiB over rest, plus 15 % (S11). Video frames through vidpost reach 1.4 GB (x4plus 5.4 GB) (S2, S7) |
| Timings | a 640x360 photo x4 (3.69 Mpx out) through the gate at 100 W: 0.1 s warm (n=3), ready 4 s after the wake (S11). Video frames: 0.60 s per frame at 100 W (S2) |
| Energy per job | the photo above: 0.0016 Wh gross, too short a job for a reliable figure (S11); video frames 0.60 Wh per 72 frames at 100 W (S2) |
| Sources | S1, S2, S3, S7 |
| Status | measured through the gate at 100 W (S11) |

### `transcoder`

NVENC video encoding on the GPU, AV1 on the CPU (SVT-AV1), from a closed list of options (never raw ffmpeg arguments).

| Field | Value |
|---|---|
| Model files | none (fixed function). NVENC p5, vbr, cq 28 (H.264 and HEVC); SVT-AV1 2.3 preset 8, crf 35, on the CPU |
| Quantisation | not applicable |
| Power | 100 W from the gate (`transcoder = 100`). The cap does not change NVENC speed: 529, 537 and 531 fps at 100, 130 and 200 W (S2) |
| NVIDIA tuning | gpu-unlock does not apply (fixed function, not re-run with it on) (S3) |
| Model-specific settings | AV1 is requested explicitly and runs on the CPU, never silently replaced by H.264 |
| VRAM | declared 300 MB; 60 s 1080p to 720p H.264 peaks at 624 MiB of card use, 197 MiB over rest (S11) |
| Timings | 20 s of 1080p: NVENC about 2.5 s, SVT-AV1 preset 8 7.3 s with 63 CPU core-seconds; 720p: NVENC 1.5 s, AV1 4.6 s (S2). Other runs of the AV1 case on the 20 s clip gave 6.5 and 7.0 s |
| Energy per job | through the gate at 100 W, 60 s of 1080p (1440 frames) to 720p H.264: 2.56 s, 0.034 Wh gross, about 42,600 frames per Wh (S11). NVENC about 0.03 Wh for 20 s of 1080p (S2); CPU energy is not measured (RAPL needs root) |
| Sources | S2, S3 |
| Status | measured through the gate at 100 W (S11); AV1 on the CPU not re-measured |

### `stt`

faster-whisper (CTranslate2) speech to text for voice notes, es/ru/en.

| Field | Value |
|---|---|
| Model files | large-v3-turbo (CTranslate2 format), downloaded into the `stt-models` volume |
| Quantisation | int8 (default). float16 and int8_float16 were compared (below) |
| Power | 100 W from the gate (`stt = 100`). A 3 min clip: 5.3 s at 100 W, 4.9 s at 130 W, 4.7 s at 240 W: 240 W is 11 % faster than 100 W for 28 % more energy (S11) |
| NVIDIA tuning | gpu-unlock changes nothing: 161 s of audio, float16 6.21 s stock vs 6.01 s unlocked, int8 2.49 s vs 2.47 s at 200 W (S3). The stop is SIGKILL after 10-11 s (no `--init` in the container) |
| Model-specific settings | languages es, ru, en; the container's transcription options are fixed by the image in service |
| VRAM | declared 1540 MB: peak 1767 MiB of card use, 1339 MiB over rest, plus 15 % (S11) |
| Timings | median in use 0.7 s for a 12 s note (n=16, cap not recorded) (S5). Bench: 161 s of audio in 2.47 s (int8), 2.48 s (int8_float16), about 6 s (float16) at 200 W unlocked (S3). Cloud speech to text, for comparison only: median 0.5 s, p90 0.9 s (S5) |
| Energy per job | a 182 s Spanish clip (synthetic speech, int8): 0.131 Wh gross at 100 W, 0.145 at 130 W, 0.168 at 240 W, so 1391, 1256 and 1088 audio seconds per Wh (S11). Real speech with noise is harder; not measured. The gate ledger shows 0.68 Wh per job, almost all idle wait |
| Sources | S3, S5, S7 |
| Status | measured through the gate (S11). Open: 30 s and 300 s clips (short voice notes are the common case) |

### `llm`

llama.cpp serving a local chat and vision model, two slots. The RTX 3060 Ti numbers in the field table predate the gate and
gpu-unlock. For a 6 GB card (GTX 1660 SUPER, Turing, no tensor cores) the model is Qwen3.5-4B Q4_K_M (`LLM_MODEL`, 65k context,
`GATE_NEED_LLM=5000`). Both cards were measured on 2026-11-19 with long prompts:

| Long prompts (2026-11-19, thinking off) | GTX 1660 SUPER, Qwen3.5-4B Q4_K_M | RTX 3060 Ti, Gemma 4 E4B Q4_0 |
|---|---|---|
| Start through the gate (container + model) | 3.3-4.3 s | 8.3 s |
| Prompt reading | 211-220 tok/s at 14k, 192 at 24k, ~170 at 32k (flash attention, batch size and q8 cache change nothing: the hybrid linear-attention layers set it) | 2870-3070 tok/s at 15-24k |
| Generation | 53-70 tok/s, 41-47 at a 24-35k depth | 75-79 tok/s at a 15-24k depth |
| A Hermes compaction (read 24k, write the summary) | 170 s (2107 tokens written) | 19.4 s (818 tokens written) |
| The turn after it (re-read ~15k) | 77 s | 5.7 s |
| Prompt cache restore (`LLM_SLOTS_DIR`, llama.cpp v0.7.0) | 14k tokens back in 3.8 s with the start; the next turn read 21 tokens in 0.4 s | not measured (the run used llama.cpp v0.6.0) |

Gemma 4 E4B on the 1660 read a long prompt slower than Qwen (189-190 vs 211 tok/s) and generated slower (44 vs 53 tok/s), so Qwen
is the better choice for the 6 GB card.

| Field | Value |
|---|---|
| Model files | `gemma-4-E4B_q4_0-it.gguf` and the vision projector `gemma-4-E4B-mmproj-Q8_0.gguf` |
| Quantisation | Q4_0 weights, Q8_0 projector |
| Power | 130 W from the gate (`llm = 130`) on the RTX 3060 Ti; 100 W on the Pascal card (section 3.1) |
| NVIDIA tuning | gpu-unlock gives nothing for Q4: 3487 vs 3499 tok/s prompt and 91.0 vs 91.0 tok/s generation at 130 W; 3978/100.1 vs 3980/100.2 at 200 W. A BF16 prefill on a small model gains 26-30% (section 5) |
| Model-specific settings | `-ngl 99 -fa on -c 81920 -np 2 -kvu --jinja`: 80k context shared by two slots because the agent needs at least 64k; 96k plus vision left too little VRAM for the upscaler and NVENC. With `LLM_SLOTS_DIR` also `--slot-save-path /slots/` (the gate's prompt cache across the idle stop, gate/README.md) |
| VRAM | declared 5200 MB; documented 5.1 GB (not a sampled peak). With every other service loaded, 7.1-7.5 GB of the 8 GB |
| Timings | a Hermes-sized turn, sweep 2026-10-10 (before gpu-unlock): 100 W 7.3 s, 130 W 5.7 s, 159 W 5.3 s, 210 W 5.1 s, 250 W 5.0 s (S4) |
| Energy per job | same turn: 0.20, 0.20, 0.23, 0.29 and 0.33 Wh at 100, 130, 159, 210 and 250 W (S4) |
| Sources | S3, S4 |
| Status | measured, before the gate and before gpu-unlock. Open: through the gate, with gpu-unlock |

#### The same model on a GTX 1070 Ti (Pascal 8 GB, no gate), 2026-12-01

Gemma 4 E4B Q4_0 + vision on llama.cpp v0.7.0 (`llm/Dockerfile`, which builds for `CUDA_ARCH` 61 among others), with `--slot-save-path`
so that a stop saves the conversations' prompt cache and a start restores it. All numbers below were taken with nothing else on the
card (both slots idle, load under 1), one cold read of a ~24k-token prompt on the auxiliary slot.

| Options | Prompt read | Generation | VRAM |
|---|---|---|---|
| `-fa on` (default batch 512) | 487 tok/s (24,131 tokens in 49.5 s) | 37.6 tok/s | 5.8 GB |
| **`-fa on -ub 1024 -b 2048` (chosen)** | **505 tok/s (47.8 s)** | **37.4 tok/s** | 6.0 GB |
| `-fa on -ub 2048 -b 2048` | 488 tok/s | 36.7 tok/s | 6.5 GB |
| `-fa off` | 658 tok/s (36.7 s) | 20.5 tok/s | 7.3 GB |
| `-fa off -ub 1024` | did not start (out of VRAM) | - | - |

Without flash attention a cold read is 35% faster but every answer is generated at about half the speed and the card is left with
0.7 GB: most turns are warm (only the new message is read), where generation dominates, so flash attention stays on.

Power cap (`-fa on`, a ~19k-token cold read; the card measured 93-109 W on average): 100 W 67.2 s / 1.74 Wh, 140 W 64.7 s / 1.84 Wh,
180 W 64.1 s / 1.94 Wh. 180 W is 5% faster for 12% more energy, so that card's profile is `llm = 100`. During a read at 100 W the card is at
100% use with the power cap active (about 1420 MHz of 1911) but its memory controller at 11-14%: the long-context attention on a
card without tensor cores is what sets the speed, not the memory nor the watts.

**The prompt cache and `--no-cache-idle-slots`.** With a unified KV (`-kvu`), llama.cpp by default saves the idle slot to its RAM prompt
cache and clears it whenever the other slot takes a task; Gemma's slot never came back from there, so every small auxiliary call (a
title, the memory review) made the next turn read the whole conversation again (with 51k tokens, about 170 s on every turn). Measured with 20k tokens and one 17-token call on slot 1 in between: 20,477 tokens re-read in 40 s without the flag, 14 tokens in
0.3 s with it. `--swa-full` (full-size SWA cache) was not the cause and does not fit 80k on 8 GB (3.2 GB more; with a q8_0 cache it
fits at 7.5 GB but still re-read and reads slower). `run_services.sh` passes the flag on every host.

### `tts`

Piper text to speech on the CPU, voice chosen by the text's language. No GPU use.

| Field | Value |
|---|---|
| Model files | one Piper voice per language, set by `VOICE_ES` and `VOICE_RU` |
| Quantisation | not applicable (CPU, ONNX) |
| Power | not applicable (CPU service) |
| NVIDIA tuning | not applicable |
| Model-specific settings | 4 CPU cores, 1 GB memory |
| VRAM | 0 |
| Timings | 2.6 s for 88 characters, measured on the CPU of a different machine. On the reference host: **not measured** |
| Energy per job | **not measured** (CPU) |
| Sources | S7 |
| Status | to measure (time only, on the reference host) |

### `tts-hq`

Speech synthesis on the GPU, opt-in (`TTS_HQ=1`), Ampere or newer only. The engine is Chatterbox Multilingual by default;
`TTS_HQ_ENGINE=kokoro` puts Kokoro behind the same service. The fields below are Chatterbox; Kokoro is not measured.

| Field | Value |
|---|---|
| Model files | the Chatterbox Multilingual weights (about 3 GB, downloaded on first start into the `tts-hq-models` volume) |
| Quantisation | none: plain fp32, PyTorch 2.6 (CUDA 12.4), no TF32, no `torch.compile`, no alloc conf. On Ampere fp32 is the slowest path (about 12 TFLOPS fp32 against 31 TF32 and 61 fp16 with the unlock) |
| Power | 130 W from the gate (`tts-hq = 130`). 47.2 s per job at 100 W, 40.2 s at 130 W (18 % faster for 6 % more energy), 43.4 s at 240 W: slower than 130 W, with a thermal slowdown in one of three jobs (S11) |
| NVIDIA tuning | gpu-unlock would apply (fp32 matmuls could use TF32) but nothing was enabled or measured |
| Model-specific settings | reference voices are the `.wav` files in the voices folder; ready in about 35 s every time (model load and warm-up, not disk) |
| VRAM | declared 5300 MB: peak 5033 MiB of card use, plus 15 % over the resting use (S11). It cannot share the card with `llm` |
| Timings | three public-domain paragraphs (es, en, ru), about 65 s of speech per job: 40.2 s at 130 W, warm; ready 35 s after the wake (model load) (S11). Earlier setup: 16.2 s for 329 characters (S7) |
| Energy per job | 1.29 Wh gross at 100 W, 1.42 at 130 W, 1.89 at 240 W: 49.6, 47.0 and about 35 seconds of speech per Wh (S11) |
| Sources | S1, S7 |
| Status | measured in fp32 through the gate (S11). Open: TF32 or bf16 (gpu-unlock would apply) |

### `mosher`

Datamosh effect service (FFglitch), CPU only: no GPU memory, no power.

| Field | Value |
|---|---|
| Model files | none (an effect, not a model) |
| Quantisation | not applicable |
| Power | not applicable |
| NVIDIA tuning | not applicable |
| Model-specific settings | 4 CPUs, 3 GB memory, 1 GB tmpfs for the work |
| VRAM | 0 |
| Timings | 2.7-3.0 s typical, 7.4 s for a 3.9 MB clip (n=3) (S7) |
| Energy per job | not applicable (CPU energy is not measured) |
| Sources | S7 |
| Status | measured |

### `resolve`

Video editor session, an external service: not a container. The client (the Resolve MCP wrapper) starts and closes it on a private virtual display; the gate only grants the lease, recognises the process, and asks it to close (see `gate/README.md`, "External services"). The port is only an id.
Render rates measured outside the gate are in sections 5 and 7.

| Field | Value |
|---|---|
| Model files | none (an application, not a model) |
| Quantisation | not applicable |
| Power | no profile yet: it runs at the limit in force until the gate's bench mode has measured it |
| NVIDIA tuning | not applicable |
| Model-specific settings | idle close request after 300 s (`GATE_IDLE_RESOLVE`); exclusive with `vidgen`, evicts an idle `imggen` or `llm` like any service |
| VRAM | 2500 MB declared, provisional: to be replaced by the bench's measured peak |
| Timings | not measured; the ready budget is 120 s |
| Energy per job | not measured |
| Sources | S1 |
| Status | to measure |

## 5. gpu-unlock: what it changes, and the A/B behind the power choice

Source S3 for everything in this section: measurements of 2026-10-28, 2026-10-29 and 2026-11-07, and a second A/B on the image
tiers of 2026-11-23 (at the end). The platform facts of section 2 are S8.

**What it is.** A third-party DKMS module (`Zagitta/gpu-unlock` 2.0.0, with firmware extracted from a newer NVIDIA driver) that lifts the
half-rate limit GeForce cards put on tensor-core math with FP32 accumulate and on TF32, before the stock driver binds, through a
firmware bug. Nothing is flashed. It does nothing unless `gpu_unlock.targets=all` is on the kernel command line, and a boot without
it is stock. It does not apply to Pascal cards (no tensor cores). FP16 with FP16 accumulate, INT8 and plain FP32 already run at full
rate and do not change.

**Where it pays and where it does not** (same host, kernel and driver 595.71.05, two boots with the parameter and three without; 200 W unless noted):

| Workload | Cap | Stock | Unlocked | Change |
|---|---|---|---|---|
| Matmul 8192, FP16 / BF16 with FP32 accumulate (TFLOPS) | 200 W | 36.1 / 36.9 | 61.4 / 61.0 | +65 to +70% |
| TF32 matmul / cuDNN conv3x3 FP16 (TFLOPS) | 200 W | 18.4 / 36.8 | 31.0 / 60.9 | +68% / +65% |
| FP16 accumulate / INT8 (TOPS) / FP32 CUDA cores | 200 W | 57.4 / 33.9 / 12.3 | 57.9 / 34.0 / 12.3 | 0% |
| Matmul BF16 8192 | 100 W | 26.0 | 27.1 | +4% (power bound) |
| ComfyUI SDXL 1024, 25 steps (s per image) | 100 W | 18.8 | 18.2 | -3% |
| | 130 W | 16.0 | 11.8 | -26% |
| | 160 W | 14.8 | 10.7 | -28% |
| | 200 W | 14.0 | 9.9 | -29% |
| | 250 W | 13.6 | 9.5 | -30% |
| Wan 2.2 TI2V-5B, 832x480, 49 frames, 30 steps (s per step) | 100 W | 6.04 | 5.51 | -9% |
| | 200 W | 4.83 | 3.57 | -26% |
| | 250 W | 4.77 | 3.49 | -27% |
| llama.cpp Gemma 4 E4B Q4_0, prompt / generation (tok/s) | 130 W | 3487 / 91.0 | 3499 / 91.0 | 0% |
| | 250 W | 4134 / 101.5 | 4098 / 101.2 | 0% |
| llama.cpp Gemma 3 1B **BF16**, pp512 / pp4096 (tok/s) | 200 W | 13311 / 14193 | 16793 / 18382 | +26% / +30% (generation 0%) |
| faster-whisper large-v3-turbo, 161 s audio, float16 / int8 (s) | 200 W | 6.21 / 2.49 | 6.01 / 2.47 | about 0% |
| Real-ESRGAN x4plus 512 to 2048 px, FP32 with TF32 / FP16 (s) | 200 W | 1.452 / 0.697 | 1.344 / 0.618 | -7% / -11% |
| Blender 5.1 Cycles OptiX, 4K, 64 spp (s) | 200 W | 14.14 | 14.18 | 0% |
| Resolve 21.1.1, 1080p Noise Reduction + Beauty (render fps) | 100 W / 200 W | 3.49 / 6.36 | 3.64 / 6.75 | about 0% |
| Resolve Super Scale 2x, 1080p (render fps) | 100 W / 200 W | 4.54 / 7.10 | 4.74 / 7.41 | about 0% |
| Resolve 4K DNG, Super Scale 2x + Noise Reduction + Relight, 48 frames, fresh Resolve per render (s) | 200 W | 389 | 393 | 0% |
| Resolve Magic Mask, 240 frames 1080p (s) | 200 W | 18.5 | 21.4 | about 0% (node graph differed: read as "no gain") |
| NVENC | any | no change from the cap | not re-run | fixed function |

The 2026-11-07 repeat of the image workloads (7 images per cap, first discarded, power sampled every 0.5 s, seconds / Wh gross per image):

| Workload | Cap | Stock | Unlocked |
|---|---|---|---|
| SDXL base 25 steps | 100 W | 18.8 / 0.517 | 18.8 / 0.518 |
| | 130 W | 16.0 / 0.570 | 12.3 / 0.434 |
| | 160 W | 14.8 / 0.645 | 11.1 / 0.482 |
| | 200 W | 14.0 / 0.772 | 10.3 / 0.555 |
| Lightning 4 steps | 100 W | 2.96 / 0.079 | 2.78 / 0.074 |
| | 130 W | 2.67 / 0.087 | 2.20 / 0.069 |
| | 160 W | 2.51 / 0.095 | 2.06 / 0.072 |
| | 200 W | 2.42 / 0.107 | 1.97 / 0.081 |
| Lightning 8 steps | 100 W | 4.43 / 0.119 | 4.17 / 0.112 |
| | 130 W | 3.92 / 0.133 | 3.13 / 0.103 |
| | 200 W | 3.52 / 0.171 | 2.75 / 0.127 |
| Blender Cycles 4K, no denoise | 100 W | 15.9 / 0.434 | 16.0 / 0.436 |
| | 130 W | 14.6 / 0.512 | 14.7 / 0.515 |

**Why 130 W.** At 100 W the unlocked card is power bound (about 788 MHz under load for SDXL) and gains 0-9%. From 130 W up the gain is
23-30% less time for 21-24% less energy per image, so the best energy per image moved from 100 W (stock) to 130 W (unlocked) for
SDXL and Lightning. That is the reason `imggen` and `vidgen` are at 130 W. `llm` (its own sweep, S4) and `tts-hq` (S11) are at 130 W
too, from their own measurements, and the other profiles are at 100 W. The 130 W of the diffusion services therefore **assumes
gpu-unlock is on**: with a stock boot the cheapest point for SDXL is 100 W. Blender and NVENC are unaffected. Wan 5B video also gained
(-9% at 100 W, -26% from 200 W up). klein and Z-Image were compared later, at 130 W only (below). H3 was **never compared** stock
against unlocked: its 130 W comes from its own sweeps with the unlock on (S2, S12).

**Stability and energy** (15 minutes of sustained BF16 8192 matmul at 200 W, one 1024-cubed product per minute checked against an FP64 reference):

| | Stock | Unlocked |
|---|---|---|
| TFLOPS, first to last minute | 36.2 to 35.6 | 59.2 to 58.5 |
| Maximum relative error vs FP64 | 0.00355 | 0.00355 |
| Average power | 199.3 W | 199.5 W |
| Temperature, average / maximum | 70.3 / 73 C | 70.5 / 73 C |
| Fan, maximum | 83% | 82% |
| Average SM clock | 1865 MHz | 1585 MHz |
| GFLOPS per watt | 179 | 293 (+64%) |
| New Xid / AER / DPC kernel messages | 0 | 0 |

Diffusion outputs were bit-identical in the Wan A/B. Nothing measured got slower. The card does more work per joule, so at the cap it
runs lower clocks. The reported clock is live, not the frozen clock of an upstream report about another card.

**Reading.** It pays where software does FP16/BF16 math with FP32 accumulate or TF32 on the tensor cores (PyTorch's default): diffusion
image and video, BF16/FP16 prefill, FP16/TF32 CNNs such as upscalers (7-11% here). It does not pay for INT8 and FP16-accumulate paths:
TensorRT-built apps (Resolve), quantised llama.cpp models, faster-whisper, Cycles, NVENC.

**Costs and how to undo.** A tainted kernel (unsigned out-of-tree module), third-party code exploiting NVIDIA's signed boot firmware at
every boot, about 88 MB more per initramfs (check the free space in `/boot` before a kernel update), and the module must
be built for every new kernel. It re-unlocks on resume from suspend to RAM, not hibernation. Undo: remove `gpu_unlock.targets=all` from
`GRUB_CMDLINE_LINUX_DEFAULT`, `update-grub`, reboot; `apt remove gpu-unlock-dkms gpu-unlock-firmware` removes the module and the
initramfs hooks. For one stock boot, delete the parameter in the GRUB edit screen. Two upstream reports to know (state of 2026-10-29): five
cards behind one PCIe switch lost the whole switch (DPC, Xid) hours after unlocking and recovered when stock; and in a passthrough guest a
reboot without the parameter kept the card unlocked until a power cycle. On the bare-metal reference host a warm reboot without the
parameter gave stock numbers every time.

**A/B on the image tiers (2026-11-23, a second host with the same card).** One host, one container and a 130 W cap; one run with the
module not loaded (stock), one with `gpu_unlock.targets=all`. Warm median of 5 (4 for the stock klein and Z-Image runs), 1024x1024, driver 595.112.07,
ComfyUI v0.46.0 with torch 2.14.1 (CUDA 13 wheels), a desktop session and a streaming server idle on the card (about 290 MiB):

| Tier | Stock | Unlocked | Time | Energy per picture, stock to unlocked |
|---|---|---|---|---|
| SDXL-Lightning, 4 steps | 2.75 s | 2.34 s | -15% | 0.083 to 0.066 Wh |
| FLUX.2 klein 4B, 4 steps | 7.53 s | 5.71 s | -24% | 0.217 to 0.154 Wh |
| Z-Image Turbo bf16, 8 steps | 26.5 s | 23.3 s | -12% | 0.755 to 0.618 Wh |

The runs are for comparing with each other, not laboratory figures (five pictures per tier, a desktop on the card). Image container
needs with those versions: `gpu-host/imggen/Dockerfile.cu130` (a C compiler for Triton, and a
separate `exec` tmpfs for its cache, because Docker mounts `--tmpfs` as `noexec`).

**Trap when measuring Resolve.** Compare fresh Resolve instances only: the same render took 626 s in a Resolve open for hours and 389 s
in a fresh one (a stale stock run against a fresh unlocked run looked like -40 to -52%, which was the session, not the unlock). Start and
quit Resolve around every timed render. A second large 4K render in a row failed with GPU memory full, stock and unlocked alike.

**Not measured.** gpu-unlock on H3, general-x4v3, RIFE and Chatterbox (needs two reboots, one of them a stock boot).

## 6. What the agent is told, next to what was measured

`gateway models` prints these lines (`MEDIA_MODELS` in `aibridge/gateway.py`). They are quoted verbatim: the selftest fails when the
catalog changes and this table does not. "Measured here" is this file's number for comparison; a mismatch is an item to fix in the
catalog or to re-measure, not something to hide.

| Verb | Mode (catalog) | Bench text (catalog) | Measured here |
|---|---|---|---|
| image | `--quality better` | `1024x1024: 6.5 s (19 s cold)` | test instance 130 W 6.5 s / 19 s (S6); production 130 W warm 7.1 s, 27.5-37.8 s when the container had to wake (S5) |
| image | `--quality photo` | `1024x1024: about 21 s warm` | bf16 through the gate 21.1 s warm at 130 W (S12) |
| image | `--quality fast (default)` | `1024x1024: about 2.7 s warm` | 2.65-2.67 s warm at 130 W through the gate (S12) |
| makevideo | `--secs 2\|3\|5\|8\|10\|15\|20\|30 [--from PHOTO\|VIDEO]` | `measured per job (GPU free, model may need loading): 2 s ~1.6 min warm on the current video stack; 3 s ~4.3 min, 5 s ~7 min, 10 s ~7.5-15 min, 30 s ~22 min on the older one (not re-measured, likely shorter now); waiting behind other jobs or a running Resolve comes on top` | section 4 `vidgen` timings: 2 s 94.8-97.9 s on the current stack (2026-12-01); older stack: 3 s about 256 s, 5 s about 418 s, 10 s about 446 s (S5) |
| enhance | `--fps 48 \| --scale 2 \| --slow` | `a 5 s 832x480 clip, both (2x size and 48 fps): about 60 s warm, plus about 1 s to wake the service` | 59.2 s warm at 100 W, ready 1 s after the wake (S11) |
| upscale | `IN OUT` | `seconds per picture` | x4 of a picture through the gateway, end to end, about 11 s (2026-12-01); the service alone 0.1 s for a 640x360 photo at 100 W |
| transcode | `IN OUT` | `depends on length` | NVENC 2.5 s for 20 s of 1080p; AV1 7.3 s (S2) |
| mosh | `MOTION OUT.mp4` | `depends on length` | 2.7-3.0 s typical (S7) |

## 7. Evaluated, not installed, and tools outside the gate

The first two rows have no tier, service or entry in the gate, and nothing launches them; the Wan, SeedVR2 and BiRefNet rows are
bench-only. DaVinci Resolve is listed for what was measured outside its gate service (section 4); EffectCraft is not a gate service.

| Item | What was measured | Status |
|---|---|---|
| MiniMax H3-Image w4a8 (12.5 GB) with the Qwen3-VL nvfp4_awq encoder (15.7 GB, shared with video) | 130 W set by hand with the gate in busy mode, `expandable_segments`. 56-64 s for a 1 MP picture, 72 s at 1536, 94 s at 2048, 52 s at 1216x832; an edit with one photo 128 s; with two photos 184 s and a wrong result. Peak 7.5 GB VRAM and about 15 GB RAM: the model does not fit in 8 GB and is streamed from RAM every step. Energy not measured (upper bound 130 W x 60 s = 2.2 Wh). The limits of `imggen` (150 s job timeout, 16 GB container) would not hold it. Offering it to other people needs written authorisation from the vendor (`gateway models` lists it as not installed) (S6) | evaluated, not installed. To measure before deciding: 100 and 160 W, 3 runs of 1 MP |
| ComfyUI-H3-FaceRefine (re-draws small faces in an H3 video) | canvas 512, denoise 0.4, 8 steps, er_sde, yolov8m face detector. Adds 222-234 s to a 3 s clip (the clip itself took 277 s). A face of 8 px fails, 49 px works, the node uses 30 px: the 20 px figure in the catalog is not measured. About 8.3 Wh gross, estimated, not measured. VRAM and RAM peak not recorded (S6) | evaluated, not installed. To measure: pixel threshold 15/20/30 px and peak memory |
| Wan 2.2 14B I2V fp8 + 4-step LoRA (ComfyUI) | bench only, 29 GB RAM peak so never next to the LLM. 33 frames at 130 W 69 s / 2.06 Wh; at 100 W 113 s / 2.50 Wh; 81 frames at 100 W 322 s / 7.20 Wh. About 1.0-1.4 Wh per second of video (S2) | bench only |
| Wan 2.2 TI2V-5B (ComfyUI fp16) | 49 frames at 100 W 153 s / 3.41 Wh (S2) | bench only |
| SeedVR2 3B int8 | 72 frames to 1080p: 736 s / 16.4 Wh at 100 W, 616 s / 17.2 Wh at 130 W, 6.9-7.0 GB (S2) | bench only, slow premium option |
| BiRefNet (matting) | run at 130 W in the bench, no figures recorded here | bench only, **not measured** |
| DaVinci Resolve | gate service `resolve`: leased, 2500 MB declared (provisional), no power profile, so it runs at the limit in force (240 W at rest). Outside the gate: Noise Reduction + Beauty 1080p 3.49 fps at 100 W and 6.36 fps at 200 W, flat above 200 W (memory bound); it took about 7 GB of VRAM, far above the declared figure, so it could not sit next to `imggen` or `vidgen`. gpu-unlock changes nothing (section 5) (S3) | to measure: best cap above 200 W and Wh per render, fresh Resolve per render |
| EffectCraft | CPU effects engine, not a gate service. Rendering a 5 s 720p title took about 3 s. "CPU only" is assumed, not measured (no VRAM sampling was done); CPU energy cannot be measured without RAPL (S7) | to measure VRAM use once |

## 8. The rules for a clean measurement, and what is still open

### 8.1 Rules (what keeps the numbers uncontaminated)

1. Everything runs through the gate, one service at a time, or with the operator's busy switch on and announced. Never with the gate
   competing.
2. Before a run: the gate shows no lease and no job in flight, no VR session, no Resolve, no game, no other compute process on the card (only small desktop
   processes), and the card has rested to the same temperature. Record `nvidia-smi` process memory before the run.
3. Inputs are synthetic or public: fixed prompts, fixed seeds, generated test audio from public text, public-domain paragraphs, a
   generated test clip. Never a person's photo, voice, video or chat.
4. Record with every run: boot mode (gpu-unlock on or stock), driver, kernel, CPU governor, cap read back from `nvidia-smi` (not the
   requested one), cold or warm, seed, size, model file names, and Wh both gross and net of 18 W.
5. One discarded warm-up, then at least 3 timed runs (5 for jobs under a minute); report the median and the worst, cold and warm
   separately. VRAM is sampled every 0.5 s for the whole run (peak), with 20 s idle before and after.
6. Never change the cap outside the plan's cap sweep steps, always restore the previous limit, never leave a service up.
7. Resolve: one render per fresh instance.
8. Results go to a file on the host first. A number enters this document only with its source key, date and method.

The gate's bench mode (`POST /bench/start|watts|end`) and the recorder `bench_gate.py` implement rules 1, 2, 4 and 5 for stt, tts-hq,
Resolve, EffectCraft and, with `--recheck`, the existing profiles (45 minutes, 95 with `--recheck`).

### 8.2 Open measurements

| What to measure | What it decides |
|---|---|
| `imggen`: klein `--ref` and cold starts; `vidpost`: a cold ComfyUI start and other caps; `stt`: 30 s and 300 s clips | the missing timings of section 4 |
| `tts-hq` with TF32 or bf16 | a gain or a documented "no gain" |
| `llm` through the gate, with gpu-unlock | the numbers of its field table |
| VRAM use of EffectCraft | whether it can run next to a GPU service |
| `expandable_segments` on and off in `imggen` and `vidpost` | whether to copy it to the other images |
| CPU governor `performance` on H3 2 s, Z-Image bf16 and AV1 | the governor question |
| gpu-unlock stock against unlocked for H3, general-x4v3, RIFE and Chatterbox (two reboots; check DKMS for the running kernel first) | the biggest gap in section 5 |
| H3 text encoder int8 against nvfp4; a 4-step LoRA if one exists (about 16 GB download) | the quantisation choice |
| FaceRefine pixel threshold and peak memory | the 20 px claim |
| H3-Image at 100 and 160 W (manual, busy switch) | whether to install it |
| Resolve best cap above 200 W and Wh per render | Resolve's power profile |

## 9. Sources

| Key | Source | Date |
|---|---|---|
| S1 | code in this directory: `gate/gate.py` (`SERVICES`), `power_profiles.conf`, `imggen/server.py`, `vidgen/server.py`, `vidpost/server.py`, the Dockerfiles, `run_services.sh` | 2026-11-17 |
| S2 | video and image benches with `gpu-host/videobench/` (bench recorder: GPU power every 0.5 s) | 2026-11-07 and 2026-11-08 |
| S3 | gpu-unlock A/B (section 5), manual measurements | 2026-10-28, 2026-10-29, 2026-11-07, 2026-11-23 |
| S4 | power sweeps: Gemma turn on both cards (2026-10-09, 2026-10-10) and the SDXL and Lightning caps (2026-11-07), manual measurements | 2026-10-09 to 2026-11-07 |
| S5 | job logs and the gate's usage ledger of a running installation (39 runs: `vidgen`, `imggen`, `stt`) | 2026-11-08 to 2026-11-17 |
| S6 | manual image and FaceRefine tests on a separate ComfyUI, gate in busy mode, 130 W | 2026-11-17 |
| S7 | read-only measurement audit that recounted S2 to S6 and checked the running images and code | 2026-11-17 |
| S8 | read-only query of the reference host (`nvidia-smi`, kernel command line, cpufreq) | 2026-11-17 |
| S9 | Pascal-card benchmark of the local model (comments of `gpu_power.sh`) | 2026-10-09 |
| S10 | image bench at 100 W (ComfyUI 0df1646, 1024x1024) | 2026-11-07 |
| S11 | `bench_gate.py` session through the gate's bench mode (gpu-unlock on, driver 595.71.05, CPU governor powersave), with a 0.5 s `nvidia-smi` sidecar: 2515 samples, peak 68 C, no swap-out; invalid jobs left out (one thermal slowdown at 240 W, two warm-ups) | 2026-11-17 |
| S12 | `bench_gate.py` sessions through the gate's bench mode for imggen (three tiers) and vidgen, same setup as S11; the cache canary passed for every task (a second new (prompt, seed) as slow as the first, identical repeats 4-200x faster: the node cache is on, as in production) | 2026-11-17 to 2026-11-18 |
| S13 | driver 595.71.05 -> 595.112.07 (security), same bench method and caps, after the update: stt 100 W 5.37 s / 0.132 Wh (was 5.3 / 0.131); tts-hq 130 W 46.9 audio s per Wh (was 47.0); imggen `better` 130 W 6.91 s / 0.225 Wh (was 6.95 / 0.226); vidgen 2 s 130 W 206.9 s / 6.93 Wh (was 209.3 / 7.02); selfcheck ratio 1.14 (was 1.13), 0.3726 TFLOPS/W (was 0.3718): no change beyond noise, the unlock survived | 2026-11-18 |
