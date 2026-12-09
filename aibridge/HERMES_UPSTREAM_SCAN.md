# Hermes upgrade checklist

The image pins Hermes Agent to an exact commit (`Dockerfile.hermes-agent`, currently release v0.23.5, commit `a428f534`). Upstream moves fast, so
this page says how to move the pin safely and what to re-check. Verdicts below come from release notes, docs and PR text, never from a diff of
upstream source, so treat them as leads to confirm on the target tag.

## What can break

- **Patches.** `aibridge/patches/` holds 49 build-time patches, each anchored on exact upstream text. A patch aborts the build when its anchor does
  not match exactly once, so a failed build names the broken patch. A passing build proves only that the anchor matched, not that the behaviour survived;
  only some patches have a selftest.
- **Plugins.** `aibridge-controls`, `aibridge-feedback` and `aibridge-handoff` use the plugin API. Check that the hook names they use
  (`register_command`, `gateway_platform_event`, ...) and the plugin import layer still exist on the target.
- **`install.sh`.** Vendored as `aibridge/hermes-install.sh` (the copy from the pinned commit) with a mandatory `HERMES_INSTALL_SHA256`; on a bump, take it from the new commit and review its diff. Before vendoring, the commit pin did not cover the script that
  controls the Python and uv versions and the `pm` layout.
- **`pm` layout.** The `hermes pm install --extra telegram` workaround and the `/root/.hermes/installs/*/environments/*/venv` loop depend on it.
- **Volumes.** Whether state.db and volume contents migrate backwards is unverified. Back up the volumes before any rollout.
- **Renames.** Newer releases rename tools (`process` to `process_manage`, `cronjob` to `cronjob_manage`; old names still work), which can affect
  `persist_background_jobs` and `background_failure_notice`. `browser_*` tools were removed in v0.23 (only `browser_exec` stays), which collides with
  `browser_exec_hint`. Never use v0.22.1 (built from the wrong commit).

## Procedure (small, reversible, in order)

1. Fetch the raw target files at the target tag and search for each patch anchor and each plugin hook name by text. Output: applies, moved or gone.
2. Read the upstream PRs that may replace a patch (list below) and the release notes' tail.
3. Pin `HERMES_INSTALL_SHA256` to a reviewed `install.sh`.
4. Build a staging image under a separate tag with the target pin; recreate no stack. List every failing patch.
5. Fix or retire one patch per commit. Add a smoke test of what each patch does.
6. Test on the guest stack only, never real profiles: Telegram steer, quick commands, large files, approvals, wake and sleep, the three plugins, an MCP launch.
   Confirm `sessions.auto_prune` is false (silent deletion is never wanted).
7. Roll out to one low-risk stack, watch a few days, then the rest. The waker recreates stacks on the new image. Rollback is the old image tag, only with the volumes backed up.
8. Prefer the latest patch release of a minor line over a fresh `.0`.

## Patches: upstream overlap to check

KEEP means no upstream equivalent was seen. PARTIAL means upstream covers part. "Anchor risk" means the file changed in a past migration.

| Patch | Verdict | Note |
|---|---|---|
| api_max_request | KEEP | Upstream keeps a fixed 10 MB cap (`MAX_REQUEST_BYTES`); ours reads an env var and translates the two 413 answers. Anchor risk: that one line and the 413 text. |
| api_old_images | KEEP | Upstream forwards every inline image of the request history; ours keeps only the last user message's (transport cap for chat completions, fingerprint of the first message as sent). Anchor risk: the body-limit middleware, the handler's body parse and the `first_user` line. |
| approvals_no_ask_bridge | KEEP | Upstream approval hooks are observer-only; `approvals.unattended_mode` and the stale-card fix may overlap. |
| background_failure_notice, persist_background_jobs | KEEP / PARTIAL | Upstream tracks trailing `&` processes and keeps background subagents across stopped turns; anchor risk (process registry). |
| browser_exec_hint | KEEP | Tool description may have moved. |
| code_auto_approve | KEEP | Upstream's whole-script gate in `check_execute_code_guard` has no per-deployment off switch except `approvals.mode: off`, which also drops the terminal guards. Anchor risk: the `_presence()` line. |
| busy_own_commands | KEEP | Upstream's open PR covers plugin commands only, not quick commands. |
| busy_steer_only | PARTIAL | Upstream has `display.busy_input_mode` with `steer`; forcing it and refusing the other modes is ours. |
| cron_min_interval | KEEP | No minimum interval upstream. |
| help_menu | PARTIAL | `platforms.telegram.extra.command_menu` may cover the menu half; the `/help` body stays ours. |
| home_model_review | KEEP | No upstream switch per runtime: `auxiliary.background_review.enabled` is global. Anchor risk: the `load_background_review_settings()` gate in `_spawn_background_review` and `_review_should_defer` in `run_agent.py`; `_resolve_review_runtime` in `agent/background_review.py` (only for a review block without base_url, any failure leaves the review as upstream). |
| skills_index_lean, skill_manage_deferred | KEEP | Prefix shrink (2026-12-01). Anchor risk: `_render_skills_index` in the prompt builder, the review whitelist line of `agent/background_review.py`, the memory-guidance call of `agent/system_prompt.py`. On a bump, check that tool_search still reroutes a deferred tool called by its name. |
| home_row_custom, media_missing_notice, media_caption, orphan_voice_tag_notice, quick_command_args, repetition_loop_notice, reply_language, runaway_text_cap, steer_answers_both, video_hint, vision_native_first, memory_batch_ops_shape, text_tool_call_retry | KEEP | No upstream equivalent seen; several have anchor risk (`gateway/run_inbound.py`, `gateway/platforms/base.py`, `agent/image_routing.py`, prompt builder). `reply_language` could become a plugin hook. |
| fork_hook_origin | KEEP | The `transform_llm_output` payload has no flag for a detached fork (the automatic memory review, `/btw`), same in v0.23.5 and v1.0.0 (checked 2026-12-09). Anchor risk: the two payload lines of `apply_llm_output_transform` in `agent/turn_finalizer.py`. If upstream starts passing `turn_origin` itself, the patch can go and `aibridge-jobs` keeps working (it reads `turn_origin`). |
| telegram_large_files | PARTIAL | Upstream documents the local Bot API server; the disk-based send path is ours. |
| telegram_live_location, telegram_long_reply_file, telegram_replied_audio, telegram_loop_animation, telegram_image_preview | KEEP | Upstream equivalents are open PRs or absent. |
| telegram_video_note | UPSTREAM-HAS-IT | Upstream merged "video notes reach the agent"; retire after a check on the target tag. |

## Worth adopting after a bump

- Telegram `command_menu` config to slim `help_menu`; cron `--catch-up` and `--grace-minutes` for the job push and waker; MCP `tool_costs` and `spend_limit`.
- `display.tool_progress` per-profile settings for a verbosity command; hooks (`pre_gateway_dispatch`, `transform_llm_output`) to turn filter-style patches into plugins.
- Upstream `comfyui` skill and `plugins/image_gen` / `video_gen` slots, to plug our media services into later; Telegram webhook mode (suits sleeping machines); A2A as a base for host care (untested).

## Do not adopt

- `gateway.scale_to_zero` (treats a failed probe as idle; no wake-on-message for self-hosted Docker): our waker stays.
- `multiplex_profiles` as isolation (shared fds and memory providers): one container per person stays.
- The Blender official plugin (arbitrary Python on a port without a password), the VirusTotal MCP (uploads files to a third party), and the Comfy Cloud MCP.
- Cloud memory providers (Honcho, Mem0, Supermemory): conflict with the no-personal-data and local-first policy.
- The Hermes Webapp and dashboard exposed per person (tied to Nous sign-in, need an auth and privacy review); unreviewed community plugins and skills.
- A web UI whose licence is NOASSERTION (no code reuse in an MIT repo).
- A live `install.sh` without a hash.

## Scan of v0.23.5 (2026-11-30)

Target: v0.23.5, commit `a428f534` (2026-11-27), the latest stable; both v0.23.6 release candidates were abandoned. 1,262 commits since
v0.23.4, mostly the plugin catalog, the desktop app, the dashboard and profile/plugin binding. Upstream defers its curated notes to v0.24.0.

- **Cost of the bump.** All 44 patches apply (dry run of every patch step of `Dockerfile.hermes-agent`, in order, on a copy of the tagged
  tree; the same run on v0.23.4 applies 44/44, which checks the method). The real probe build passed too. `install.sh` is byte-identical
  (same `HERMES_INSTALL_SHA256`), `pyproject.toml` and `uv.lock` are unchanged, the state schema stays at 33 and the config version at 54,
  so the bump is the `--commit` line and a rollback is the previous image tag. The files our patches touch changed in five places only,
  none inside a patched block.
- **Probe** (local image `aibridge-hermes-probe:0.23.5` in the staging daemon, no network, no keys, next to the deployed v0.23.4 image):
  `/health` 200 with version 0.23.5, the four aibridge plugins enabled, the same startup warnings, `admission_auto_resume_realcode_test.py`
  all ok, an API turn runs up to the provider error as before, `ops/image_smoke.sh` 36 ok / 1 FAIL on both (the same known `gs` check).
- **Upstream gains for us.** Idle chats can now compact in the background on every route (`compression.idle_compact_after_seconds`, with a
  per-channel override); it is off by default. It could later replace `patches/idle_compact.py` and the waker's hold before a stop. Also
  `cron.plugin_api` (a plugin schedules one named job and reads where cron delivers) and `MessageEvent.turn_origin` (a plugin can tell a
  background process's completion turn from a person's turn). No new advisory: the only published one (GHSA-p22p-9ph6-gmrh) was fixed in
  v0.23.2.
- **Not in v0.23.5** (our patches and plans stay): Open WebUI status events (the API server still sends only its own named
  `hermes.tool.progress` SSE event), old images in requests (`api_server.py` is unchanged, fixed 10 MB cap), Telegram (adapter unchanged),
  approvals, skill-index size, MCP parking, memory across compaction, web push.
- **Risks.** Small. A gateway start waits at most 30 s for an owed default/left-core plugin (none is owed here: the probe started as fast as
  v0.23.4). Prompt-cache keep-alives now also run on the 5-minute tier, only for priced routes with a cache.
- **Coming on main** (617 commits after v0.23.5): `busy_own_commands` and `help_menu` no longer apply; platforms keep moving out of core
  into default-installed plugins (Feishu already is); a detached fork's approval is denied without asking.
- **Write safety.** `runaway_text_cap` is already write-safe. A probe that cuts or empties the last target of each patch and checks that
  a failed run changes no file found one more multi-file patch, `approval_your_turn`: a miss in `run_turn_progress.py` left the three
  locale files patched. It now checks every anchor before writing anything, and its selftest covers this case.
