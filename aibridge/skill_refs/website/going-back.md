# Going back to an earlier version (website)

## Going back ("go back to how it was yesterday", "to Monday's backup", in any language)
- `gateway web volver 2026-11-07` (also `07/11/2026`; work the date out from the message's timestamp; a weekday such as "Monday" means the last one before today. `ayer`, yesterday, and
  `anteayer`, the day before, are accepted too): lists the publishes of that day (hash, time, message), picks the last one up to the end of that day
  and puts those files in the working copy as they were, WITHOUT publishing. Then the normal flow: `vista`, send the
  pictures, ask "shall I publish?", and on their yes `gateway web publicar "MESSAGE"` (the exact
  message the command printed; add `--borrar` when it listed files that would be deleted). The result is a NEW commit on top:
  history is never rewritten and `gateway web deshacer` undoes it. `gateway web descartar` leaves things as they were.
- **Dates are commit times, not the moment of the upload.** A change made offline or left unpushed carries the day it
  was made. So read the list the command prints: if the person means another publish of that day (the last one may be
  the broken one), pick it by its code, `gateway web volver 1a2b3c4`; the codes are also in `gateway web estado`. Tell the
  person which publish you chose (its time and message) when you show the pictures.
- `gateway web volver DATE --directo` checks, publishes and verifies at once, with no pictures. Use `--directo` ONLY
  when the person said to publish it without looking ("just put it back", "publish it now", in any language); otherwise it is the same
  as publishing something unseen.
- Files that did not exist on that day would be deleted: the command lists them all. Show the list to the person and
  use `--borrar` (with `publicar`, or with `--directo`) only if they agree. Pages published from elsewhere after that day,
  and any work not published, need care: the command refuses while there are unpublished changes (publish, `variante
  guardar`, or `descartar` first).
- If it says the site had no publish up to that date, the site is younger than that date; tell them the first date.
