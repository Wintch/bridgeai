#!/usr/bin/env python3
"""Patch Hermes so that every path on which a finished reply is NOT sent says so in the log, at INFO, with the reason.

Applied at image build time (see Dockerfile.hermes-agent), after every other patch of these files, against the pinned
Hermes commit.
Usage: reply_drop_log.py <gateway/run_turn_persistence.py> <gateway/run_turn.py> <gateway/platforms/base.py>
                         <gateway/session_ingress.py>

Why: a turn once logged "response ready ... response=N chars" and then nothing at all: no "Sending response", no
delivery-ledger row, and the next queued message started. Several paths between those two points end in silence or in a
DEBUG line, so the log cannot say which one it was. The cause is NOT established; this is the evidence for the next time.

Paths that now log (lengths and session keys only, never message text):
- the turn handler hands nothing back: a muted diagnostic turn, or a result marked already_sent;
- a queued follow-up: the finished turn's reply is skipped because the turn is muted or counted as interrupted;
- the adapter's reply task: muted turn, empty handler result (was DEBUG), reply sent as the voice note's caption (no
  "Sending response" line for it; left out when patches/delivery_log.py already logs one there), task cancelled;
- the shared runtime: a busy follow-up's reply task cancelled, or a settled reply with no adapter to take it.

The captioned photo/video path logs its own line (media_caption.py).

Each replacement must match exactly once; anything else aborts before any file is written, so a Hermes commit bump that
changes this code fails the build loudly. Re-running on already-patched files is a no-op.
"""
import sys

MARK = "# aibridge-patch: reply_drop_log"


def replace_once(src: str, old: str, new: str, what: str) -> str:
    n = src.count(old)
    if n != 1:
        sys.exit(f"patch failed: {what}: expected 1 match, found {n}")
    return src.replace(old, new, 1)


def write_atomic(path: str, text: str) -> None:
    """Write via a temp file in the same directory + os.replace, so a crash never leaves a half-written target."""
    import os
    import shutil
    tmp = path + ".aibridge-tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
        shutil.copymode(path, tmp)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


def patch_persistence(src: str) -> str:
    src = replace_once(
        src,
        "        if diagnostic_wake_muted(event):\n"
        "            return None\n",
        "        if diagnostic_wake_muted(event):\n"
        "            if response:\n"
        f"                logger.info(\"Reply not sent for session %s (%d chars): muted diagnostic turn\",  {MARK}\n"
        "                            session_key or \"?\", len(str(response)))\n"
        "            return None\n",
        "muted turn in the turn handler",
    )
    return replace_once(
        src,
        "                event._streamed_final_response = str(response or \"\")\n"
        "            return None\n",
        "                event._streamed_final_response = str(response or \"\")\n"
        "            if response:\n"
        f"                logger.info(\"Reply text not sent again for session %s (%d chars): the result is marked already_sent \"  {MARK}\n"
        "                            \"(streamed, or sent before a queued follow-up)\", session_key or \"?\", len(str(response)))\n"
        "            return None\n",
        "already_sent in the turn handler",
    )


def patch_run_turn(src: str) -> str:
    src = replace_once(
        src,
        "        if turn_ctx.mute_notification_reply:\n"
        "            return\n",
        "        if turn_ctx.mute_notification_reply:\n"
        "            if isinstance(response, dict) and response.get(\"final_response\"):\n"
        f"                logger.info(\"Reply before the queued follow-up not sent for session %s (%d chars): muted diagnostic turn\",  {MARK}\n"
        "                            turn_ctx.session_key or \"?\", len(str(response[\"final_response\"])))\n"
        "            return\n",
        "muted turn before a queued follow-up",
    )
    return replace_once(
        src,
        "            await self._run_agent_deliver_first_response(turn_ctx, adapter, response, result, stream_task)\n"
        "\n"
        "        updated_history = result.get(\"messages\", history)\n",
        "            await self._run_agent_deliver_first_response(turn_ctx, adapter, response, result, stream_task)\n"
        "        elif isinstance(response, dict) and response.get(\"final_response\"):\n"
        f"            logger.info(\"Reply before the queued follow-up not sent for session %s (%d chars): the turn counts as \"  {MARK}\n"
        "                        \"interrupted\", session_key or \"?\", len(str(response[\"final_response\"])))\n"
        "\n"
        "        updated_history = result.get(\"messages\", history)\n",
        "interrupted turn before a queued follow-up",
    )


def patch_base(src: str) -> str:
    src = replace_once(
        src,
        "                if diagnostic_wake_muted(event):\n"
        "                    response = None\n",
        "                if diagnostic_wake_muted(event):\n"
        "                    if response:\n"
        f"                        logger.info(\"[%s] Reply not sent for session %s: muted diagnostic turn\", self.name, session_key)  {MARK}\n"
        "                    response = None\n",
        "muted turn in the reply task",
    )
    src = replace_once(
        src,
        "                logger.debug(\"[%s] Handler returned empty/None response for %s\", self.name, event.source.chat_id)\n",
        f"                logger.info(\"[%s] Handler returned empty/None response for %s\", self.name, event.source.chat_id)  {MARK}\n",
        "empty handler result",
    )
    # delivery_log (the unsent-reply detector's "Sending response" line) logs a voice caption itself: one line per reply.
    src = src if "# aibridge-patch: delivery_log" in src else replace_once(
        src,
        "                if not _tts_paths and _tts_requested_path is not None:\n"
        "                    with contextlib.suppress(OSError):\n"
        "                        os.remove(_tts_requested_path)\n",
        "                if not _tts_paths and _tts_requested_path is not None:\n"
        "                    with contextlib.suppress(OSError):\n"
        "                        os.remove(_tts_requested_path)\n"
        f"                if _tts_caption_delivered:  {MARK}\n"
        "                    logger.info(\"[%s] Reply (%d chars) went as the voice caption for session %s; no separate text send\",\n"
        "                                self.name, len(text_content), session_key)\n",
        "reply sent as the voice caption",
    )
    return replace_once(
        src,
        "            expected = asyncio.current_task() in self._expected_cancelled_tasks\n",
        "            expected = asyncio.current_task() in self._expected_cancelled_tasks\n"
        f"            logger.info(\"[%s] Reply task cancelled for session %s (expected=%s); it sends nothing more\",  {MARK}\n"
        "                        self.name, session_key, expected)\n",
        "cancelled reply task",
    )


def patch_ingress(src: str) -> str:
    src = replace_once(
        src,
        "            delivered = await deliver_response(adapter, delivery_event, session_key, response)\n"
        "        except Exception as exc:\n",
        "            delivered = await deliver_response(adapter, delivery_event, session_key, response)\n"
        f"        except asyncio.CancelledError:  {MARK}\n"
        "            logger.info(\"[%s] Queued follow-up reply task cancelled for session %s; it sends nothing more\",\n"
        "                        adapter.name, session_key)\n"
        "            raise\n"
        "        except Exception as exc:\n",
        "cancelled busy follow-up",
    )
    return replace_once(
        src,
        "                        authority.pending_deliveries[row['admission_id']] = delivery\n"
        "            handed = True\n",
        "                        authority.pending_deliveries[row['admission_id']] = delivery\n"
        "                else:\n"
        f"                    logger.info('Reply not handed to delivery for admission %s: no adapter for its source',  {MARK}\n"
        "                                row['admission_id'])\n"
        "            handed = True\n",
        "settled reply without an adapter",
    )


def main(paths: list) -> None:
    patches = (patch_persistence, patch_run_turn, patch_base, patch_ingress)
    todo = []
    for path, patch in zip(paths, patches):  # patch everything in memory first: one stale anchor writes nothing
        src = open(path, encoding="utf-8").read()
        if MARK in src:
            print("already patched, nothing to do:", path)
            continue
        todo.append((path, patch(src)))
    for path, text in todo:
        write_atomic(path, text)
        print("patched:", path)


if __name__ == "__main__":
    if len(sys.argv) != 5:
        sys.exit(__doc__)
    main(sys.argv[1:])
