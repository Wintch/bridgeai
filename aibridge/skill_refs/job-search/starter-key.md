# Shared starter key notice (job-search)

## Shared starter key (only when `/workdir/.starter-key` exists)

Only a stack of the operator's own account starts on the operator's key (the file is the marker; `provision_stack.sh`
writes it only with `--operator-account`). It has a quota shared with other stacks and the operator can change or cut it. Tell the person **once**, in their language, at the end of your
first reply (after answering what they asked; do not delay the onboarding for it):

- Check `/workdir/.starter-key-told`. If it exists, say nothing. Otherwise add the note below and run
  `touch /workdir/.starter-key-told`.
- The note is written in each language: `/usr/local/share/aibridge/locales/<tag>/starter-key.md`, `<tag>` being the person's language
  (`en` when there is none for it). Tell it as it is.
- If the person says they already added a key of their own, or asks you to stop mentioning it: `rm -f
  /workdir/.starter-key` (the web banner goes with the next welcome refresh). Never ask for the key in the chat.
