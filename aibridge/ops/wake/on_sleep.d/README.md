Every executable file in this directory runs (sorted by name) after the waker stopped a stack, env WAKE_NAME. They run in a thread of the waker,
one at a time per stack, each with a 300 s limit; nothing waits for them and a failure is only written to the journal (no alert: they review, they
do not keep anything alive). The stack is down while they run, so its files are quiet.
60-analyst reviews what is new in the stack's sessions (ops/analyst/analyst.py). It needs ops/analyst/analyst.json (copy of analyst.json.example)
listing the stacks to review; without it the hook does nothing.
70-build-watch pushes this host's build rows to the always-on machine's build watch (ops/BUILD_WATCH.md), so an update applied just before
the host sleeps reaches it. It needs ops/build_watch.env; without it the hook does nothing.
