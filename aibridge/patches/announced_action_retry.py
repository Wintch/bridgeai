#!/usr/bin/env python3
"""Patch Hermes so a reply that announces (or claims) an action without any tool call is re-prompted instead of ending the turn.

Applied at image build time (see Dockerfile.hermes-agent) against the pinned Hermes commit, AFTER text_tool_call_retry.
Usage: announced_action_retry.py <path to agent/turn_final_response.py>

Why (web and Telegram chats): models of the nemotron class end a turn with prose like "Now I'll check X. First let me look
at what is there:", "Checking the link now..." or "I'll send you the working link in a minute" (the same in Spanish and
Russian) with finish_reason=stop and no tool call in that turn. Nothing happens and the person waits for work that was
never started. The twin failure is a claim of finished work ("Updated the list", "saved", "verified all links") in a turn
where no tool ran at all. Hermes's own stall guard only knows a few English "let me now ..." shapes and is off for most
providers, so this widens the net on the same re-prompt path.

It reuses the dropped-tool-call re-prompt that text_tool_call_retry already routes text answers into: the announcing reply
and the nudge are both flagged `_dropped_toolcall_nudge`, so the pair is never persisted and the finalization pop strips an
unanswered tail pair. Both rows also carry `_announced_action_nudge`, which is how "one nudge per turn" is told apart from
Hermes's own retry counter (it is read back from the turn's own messages, so nothing has to be reset between turns).

A reply is flagged when it is plain text (no tool calls), the agent has tools, and either
  1. "announce": its last non-empty line, outside code blocks, ends on a self-action the model is about to take: a trailing
     ':' after an action verb, a future/progressive self-action phrase ("let me check", "I'll look", "checking now",
     "voy a revisar", "reviso ahora", "сейчас проверю", "проверяю"), or a short wait filler ("one moment", "dame un
     minuto", "секунду"). Only the LAST sentence counts, a reply that merely mentions a plan earlier is left alone;
     offers and conditionals ("if you want, I'll ...", "let me know ...") are ignored; so are list items, table rows and
     replies that end with a code block (the colon there introduces the block);
  2. "claim": it says in the first person that work was done (updated/saved/added/verified/checked/wrote, in en/es/ru)
     and no tool ran since the turn's own user message. Replies that carry a code block are left alone (the "work" is the
     block itself).
A reply whose last line ends with '?' is a question to the person and is never flagged by rules 1 and 2. Rule 2 never fires
when a tool ran in the turn.
  3. "outcome" (checked first, k "picture_claim" / "gpu_claim"): with a small model driving the real prompt, one session called
     no tool but a failed `tool_call` wrapper and told the person "the GPU is busy" (a result of a command it never ran); another
     ran `gateway image`, got "GPU: busy" and still answered "here it is, but the GPU was busy" with no file. So:
     a. picture_claim: a sentence says a picture is here ("here it is", "ahí te va", "aquí está", "вот", "segue", only when the
        turn is about a picture: a picture noun in that sentence or in the person's message, or `gateway image` ran; past
        _ANN_LONG_REPLY characters of prose only the gateway run counts, a long answer is not a delivery) or was made in
        the first person with a picture noun ("I generated the image", "te generé la foto", "сгенерировал картинку"), and the
        reply has no MEDIA: line naming a file, no code block, and no tool this turn sent a file (send_message, or MEDIA: in its arguments).
        A reply WITH a MEDIA: line is left to media_missing_notice (a path that does not exist gets its "could not deliver" line);
        that patch cannot see a claim with no MEDIA: line at all, which is why this case lives here.
     b. gpu_claim: a sentence states a GPU or GPU-machine state ("GPU busy/ocupada/занята", "the machine is off/apagada") and
        no `gateway <subcommand>` was executed this turn (any tool whose arguments hold it, a tool_call wrapper's inner call
        included; a call whose result is a bare {"error": ...} was refused before it ran and does not count), no tool output
        of this turn speaks of that state, and the person's own message does not say it.
     Questions and conditional sentences ("if the GPU is busy ...", "¿está ocupada la GPU?") state nothing; "I did not make the
     picture" is not a made-claim. The phrase lists are the one _ANN_OUTCOME table.
  4. "later_promise" (checked second, right after rule 3): on the web/API front a background command cannot report back. Hermes then
     answers the terminal call with `"notify_on_complete": false, "notify_unsupported": "..."`, and a reply that still says "cuando
     termine te lo envío" / "I'll let you know" / "пришлю, когда" / "te aviso quando terminar" leaves the person waiting for a
     notice that never comes (seen 2026-12-02 on the guest: a 2-second video promised "when it finishes", never delivered). So,
     only in a turn where a tool result carried notify_unsupported, a sentence that promises a later delivery or notice is
     re-prompted: say what runs and how long, ask the person to write "¿terminó?" after that time, or wait in the foreground when it
     is short. Questions, conditionals ("si querés, te aviso"), negations ("no te puedo avisar"), a promise that waits on the
     person ("cuando me escribas, te lo mando") are left alone; a reply that asks the person to check back ("escribime ¿terminó?
     en 2 minutos") is the right answer there and is not nudged by rules 1-2 either. Without
     notify_unsupported in the turn (Telegram, where the notice arrives) it never fires. It goes before rules 1-2 because a promise
     like "I'll send it when it's done" also reads as an announcement, and rule 1's nudge ("no tool ran") would be false here: a
     tool did run. Rule 3 stays first: a stated result nothing produced is the worse error. Phrases: the one _ANN_LATER table.
At most one such nudge per turn (all rules together), never in a background review / curator / cron run (told apart by the
agent's write origin, turn origin and platform), and `agent.stall_guards: false` switches it off with Hermes's own guards.
Rule 1 also leaves alone a sentence that tells the person to try again later ("try again in a few minutes", "probá en unos
minutos", "попробуйте позже"): that is what gateway's own "GPU: busy" asks the model to say.

Early alert (ops/early_alert.py): each re-prompt appends {"cat":"nudge","k":"announce"|"claim"|"picture_claim"|"gpu_claim"|"later_promise"} and a
reply that would have been re-prompted but whose turn already carried its nudge appends {"cat":"nudge_ignored"} to /workdir/.early-signals.jsonl. Categories
and counts only, never the reply or the person's text; the write can never fail the turn.

All word lists live in one place (the _ANN_* tables in HELPER below). Matching is done on lowercase text with curly quotes
and yo normalized; Spanish and Russian verbs are listed in the exact first-person forms so a plain statement ("la empresa
revisó tu CV") does not match.

Each replacement must match exactly once; anything else aborts, so a Hermes commit bump that changes this code fails the
build loudly. Re-running on an already-patched file is a no-op.
"""
import sys

MARK = "# aibridge-patch: announced_action_retry"
PREREQ = "# aibridge-patch: text_tool_call_retry"


def replace_once(src: str, old: str, new: str, what: str) -> str:
    n = src.count(old)
    if n != 1:
        sys.exit(f"patch failed: {what}: expected 1 match, found {n}")
    return src.replace(old, new, 1)


HELPER = r'''_ANN_FLAG = "_announced_action_nudge"  # aibridge-patch: announced_action_retry
_ANN_SIGNALS = "/workdir/.early-signals.jsonl"   # early alert sink (ops/early_alert.py): categories and counts, never text
_ANN_SIG_RECENT = []

# --- word tables: the ONLY place to add a verb or a phrase (all lowercase, alternations for re) ------------------------
# English: base verbs after "let me" / "I'll" / "I'm going to".
_ANN_EN_VERBS = ("check|look|see|verify|try|find|fetch|open|search|run|pull|read|review|go|dig|test|get|grab|send|add|update"
                 "|save|start|set|fix|confirm|make|put|write|create|build|do|figure|investigate|examine|inspect|double-check"
                 "|recheck|re-check|take a look|share|give|provide|prepare|compile|gather|load|download|upload|install|scan"
                 "|list|show|come back|follow up|fill|apply|edit|change|remove|delete|generate|compare|analy[sz]e|calculate")
# "let's" invites the person along ("let's go", "let's start"), so only verbs the assistant itself performs count after it.
_ANN_EN_LETS = ("check|look|see|verify|try|find|open|search|run|review|test|fetch|read|take a look|dig|examine|inspect"
                "|double-check|compare|analy[sz]e|calculate")
# A verb followed by "to be brief" / "to keep it short" is a remark about the reply, not an action ("I'll try to be brief:").
_ANN_EN_V = (rf"(?:{_ANN_EN_VERBS})\b(?!\s+to\s+(?:be|keep|stay|make it|explain|answer|help|say|put it|walk you|summari[sz]e)\b)")
# Progressive forms: list A is an announcement by itself; list B ("writing", "sending", ...) is too common in drafted
# letters and ordinary prose ("I am writing to apply"), so it needs "now" / "currently" next to it.
_ANN_EN_GERUNDS = ("checking(?!\\s+in\\b)(?!\\s+out\\b(?!\\s+(?:the|your|this|that|these|those|it|them)\\b))"  # not "checking in/out"
                   "|verifying|searching|fetching|opening|reviewing|testing|updating|saving|preparing|pulling"
                   "|gathering|generating|installing|downloading|uploading|running|looking(?! forward| for)")
_ANN_EN_GERUNDS_WEAK = "sending|writing|reading|trying|working|going|building|creating"
# Spanish: infinitives (clitics like -lo/-me/-te are allowed after them), exact first-person presents, gerunds.
_ANN_ES_VERBS = ("revisar|buscar|ver|verificar|comprobar|abrir|probar|leer|consultar|preparar|enviar|mandar|pasar|armar|crear"
                 "|generar|agregar|añadir|actualizar|guardar|escribir|hacer|investigar|analizar|chequear|mirar|intentar"
                 "|descargar|cargar|ejecutar|correr|iniciar|empezar|comenzar|confirmar|comparar|calcular|instalar|corregir"
                 "|editar|cambiar|aplicar|eliminar|borrar|poner|dar|compilar|juntar|recopilar|terminar|continuar|seguir"
                 "|responder|mostrar|compartir|fijar")
_ANN_ES_PRESENT = ("reviso|verifico|chequeo|compruebo|consulto|preparo|genero|agrego|actualizo|guardo|investigo|analizo"
                   "|descargo|ejecuto|empiezo|confirmo|corrijo|aplico|te paso|te envío|te envio|te mando|te aviso"
                   "|te muestro|te comparto")
_ANN_ES_PRESENT_AMBIGUOUS = ("busco|miro|abro|pruebo|cambio|edito|añado|escribo|armo")  # only right after ahora/ya
_ANN_ES_GERUNDS = ("revisando|verificando|buscando|chequeando|comprobando|consultando|abriendo|probando|leyendo|preparando"
                   "|generando|actualizando|guardando|enviando|analizando|investigando|descargando|ejecutando|armando")
_ANN_ES_WAIT = ("un (?:momento|momentito|segundo|segundito|minuto|minutito|ratito)|dame (?:un|una) (?:momento|momentito"
                "|segundo|minuto|minutito|ratito)|espera(?:me)? un (?:momento|segundo|minuto)|ya vuelvo|ya regreso|enseguida"
                "|ahorita|en un momento|en unos minutos|en un minuto|en breve|ahora mismo")
# Russian: exact first-person future / present forms (yo written as e), imperfective forms only count at a sentence start
# or right after a time word.
_ANN_RU_FUTURE = ("проверю|посмотрю|найду|открою|загружу|отправлю|пришлю|дам|сделаю|добавлю|обновлю|сохраню|запущу|прочитаю"
                  "|изучу|гляну|уточню|подготовлю|соберу|выполню|попробую|запишу|покажу|скину|кину|вышлю|напишу|свяжусь"
                  "|разберусь|исправлю|создам|переведу|подберу|поищу|скачаю|установлю|протестирую|подтвержу|сравню"
                  "|посчитаю|составлю|верну|вернусь|отвечу|дополню")
_ANN_RU_PRESENT = ("проверяю|смотрю|ищу|открываю|загружаю|отправляю|читаю|изучаю|добавляю|обновляю|сохраняю|запускаю"
                   "|уточняю|готовлю|собираю|выполняю|пробую|записываю|показываю|разбираюсь|исправляю|создаю|подбираю"
                   "|скачиваю|устанавливаю|тестирую|подтверждаю|сравниваю|составляю|делаю|пишу|работаю над")
_ANN_RU_LETS = ("посмотрим|проверим|глянем|попробуем|найдем|откроем|начнем|разберем|посмотреть|проверить|найти|открыть"
                "|взглянуть|глянуть|поискать|уточнить|разобраться|попробовать|сделать|прочитать|изучить|подготовить"
                "|минуту|минутку|секунду|секундочку|время")
_ANN_RU_WAIT = ("одну минуту|одну секунду|минутку|минуточку|секунду|секундочку|подождите|через (?:минуту|минутку|секунду"
                "|пару минут|несколько минут|\\d+ (?:минут|секунд|мин))|сейчас|скоро")
# Wait fillers count only as a SHORT sentence (a long one such as "the file will be ready in 3 minutes" is a fact).
_ANN_FILLER_MAX = 40
_ANN_EN_WAIT = ("one (?:moment|sec(?:ond)?|minute)|just a (?:moment|sec(?:ond)?|minute)|give me (?:a |one )?(?:moment|minute"
                "|second|sec)|hold on|hang on|hang tight|stand by|bear with me|be right back|back in a (?:moment|minute"
                "|sec(?:ond)?)|in a (?:minute|moment|sec(?:ond)?)|in a few (?:minutes|moments|seconds)|shortly|right away"
                "|momentarily")

# First-person claims of finished work. A claim must OPEN its sentence (after a few filler words) and, for a finite verb, be
# followed by a definite object that points at the assistant's own work ("updated the list", "verified all links"). That keeps
# drafted first-person text (a cover letter, CV advice: "In my previous role I created a dashboard") from reading as a claim.
# English needs the pronoun (or a sentence-initial participle: "Updated the list"); Spanish and Russian carry the person in the verb.
_ANN_EN_DONE = ("updated|saved|added|verified|checked|wrote|written|created|fixed|sent|removed|deleted|installed|ran|run"
                "|tested|confirmed|reviewed|edited|changed|generated|downloaded|uploaded|configured|applied|scheduled|fetched")
_ANN_EN_DONE_PARTICIPLE = "updated|saved|added|verified|checked|created|fixed|sent|removed|deleted|installed|tested|confirmed"
_ANN_ES_DONE = ("actualicé|guardé|agregué|añadí|verifiqué|revisé|escribí|creé|corregí|envié|eliminé|instalé|probé|confirmé"
                "|edité|cambié|generé|descargué|configuré|apliqué|comprobé|chequeé|he (?:actualizado|guardado|agregado"
                "|añadido|verificado|revisado|escrito|creado|corregido|enviado|eliminado|instalado|probado|confirmado"
                "|editado|cambiado|generado|descargado|configurado|aplicado|comprobado)")
_ANN_ES_DONE_PARTICIPLE = "actualizad[oa]s?|guardad[oa]s?|agregad[oa]s?|añadid[oa]s?|verificad[oa]s?|revisad[oa]s?"
_ANN_RU_DONE = ("обновил[аи]?|сохранил[аи]?|добавил[аи]?|проверил[аи]?|записал[аи]?|создал[аи]?|исправил[аи]?|отправил[аи]?"
                "|удалил[аи]?|установил[аи]?|протестировал[аи]?|подтвердил[аи]?|изменил[аи]?|сгенерировал[аи]?|скачал[аи]?"
                "|настроил[аи]?|применил[аи]?|загрузил[аи]?|внес(?:ла)?")
_ANN_RU_DONE_PARTICIPLE = "обновлен[аоы]?|сохранен[аоы]?|добавлен[аоы]?|проверен[аоы]?|записан[аоы]?"
_ANN_OPEN_FILLER = (r"(?:(?:готово|да|уже|также|теперь|только что|вот|ок|окей|хорошо|listo|hecho|ya|también|ahora"
                    r"|además|done|ok|okay|and|also|then|great news|good news|great|perfect|all set|so)[,:!.\s-]+){0,3}")
# Definite objects after a finite claim verb: the list, your file, all links, it.
_ANN_EN_OBJ = r"\s+(?:the|your|this|that|these|those|all|it|them|everything|both|each|every|its)\b"
_ANN_ES_OBJ = (r"\s+(?:el|la|los|las|lo|tu|tus|todo|todos|todas|este|esta|estos|estas|ese|esa|esos|esas|ambos|ambas|cada)\b")
_ANN_RU_OBJ = (r"\s+(?:все|всё|ваш\w*|твой|твою|твои|твое|этот|эту|эти|тот|ту|те|его|ее|их|файл\w*|список\w*|ссылк\w*"
               r"|заметк\w*|профил\w*|таблиц\w*|документ\w*|резюме|данные|настройк\w*|изменени\w*|код|скрипт\w*|вакансии)\b")
# Drafted text and career narrative: a reply that carries a letter frame (salutation / formal sign-off line) or tells a work
# history ("in my previous role I ...") is content for the person, not a report on this turn's work. Matched per line.
_ANN_DRAFT = (r"^\s*(?:dear\b|to whom it may concern|estimad[oa]s?\b|a quien corresponda|уважаем\w*)"
              r"|^\s*(?:sincerely|yours (?:sincerely|faithfully)|(?:best|kind|warm) regards|regards|atentamente|cordialmente"
              r"|saludos cordiales|un saludo|с уважением|с наилучшими пожеланиями)\s*[,.!]?\s*$")
_ANN_NARRATIVE = (r"\b(?:in|at|during) my (?:previous|last|former|prior|current|first|earlier) (?:role|job|position|company|post"
                  r"|employer|internship|time)\b|\bmy (?:previous|last|former) (?:role|job|position|employer)\b"
                  r"|\byears of experience\b|\bwhen i worked\b|\bduring my (?:time|tenure|career|studies)\b"
                  r"|\ben mi (?:puesto|trabajo|rol|empleo|cargo|experiencia) (?:anterior|previo)\b|\ben mi (?:último|ultimo|anterior)\b"
                  r"|\bdurante mi (?:tiempo|carrera|trayectoria)\b|\ba[nñ]os de experiencia\b|\bcuando trabaj[ée]\b"
                  r"|\b(?:на|в) (?:моей |моем )?(?:предыдущей|прошлой|последней|прежней) (?:работе|должности|роли|компании)\b"
                  r"|\bв (?:моем )?предыдущем (?:месте|опыте)\b|\bлет опыта\b|\bкогда я работал\w*\b|\bза время работы\b")
# MEDIA: followed by a file (a path or a URL), not the word MEDIA: alone in a sentence. On 2026-12-03 a nudged reply told the
# person it "did not reference MEDIA: — ..." and that mention passed as an attached file.
_ANN_MEDIA_LINE = r"\bMEDIA:\s*[`\"']?(?:[/~.]|https?://|[A-Za-z0-9_-]+/)"
# Prose longer than this is an answer, not a delivery: a picture is handed over in a line or two.
_ANN_LONG_REPLY = 1500
# Quoted spans are examples or drafts ("mention what you built, e.g. 'I created X'"), never a report.
_ANN_QUOTED = r'"[^"\n]{0,300}"|“[^”\n]{0,300}”|«[^»\n]{0,300}»'
# A bullet is judged only when a non-bullet line says the bullets are what was done ("Here is what I did:").
_ANN_LIST_CONTEXT = (r"\bwhat i(?:'ve)? (?:did|done)\b|\bhere(?:'s| is| are) (?:what|the changes|a summary)|\bchanges made\b"
                     r"|\bsummary of (?:the )?changes\b|\bi(?:'ve| have) done\b|\blo que hice\b|\bcambios realizados\b"
                     r"|\bhe hecho\b|\bчто (?:я )?сделал\w*|\bсделано\b|\bготово\b|\bвот что\b")
# Rule 2 reads only short replies: a long reply is content (a draft, advice, a report), not a bare claim.
_ANN_CLAIM_MAX = 700

# Offers and conditionals are never announcements.
_ANN_NOT_ANNOUNCEMENT = (r"^(?:if|when|once|unless|should|in case|whenever|si|cuando|una vez|en caso de|если|когда|как только)\b"
                         r"|\bif you(?:'d| would)? (?:want|like|need|prefer|wish)\b|\blet me know\b|\bwould you like\b"
                         r"|\bdo you want\b|\bfeel free\b|\bsi (?:quieres|querés|necesitas|gustas|prefieres|deseas)\b"
                         r"|\bavísame\b|\bavisame\b|\bdime\b|\bhazme saber\b|\bquieres que\b|\bquerés que\b|\bte gustaría\b"
                         r"|\bесли (?:хотите|хочешь|нужно|надо|нужен|нужна|понадобится|желаете|угодно)\b|\bдайте знать\b"
                         r"|\bдай знать\b|\bскажите\b|\bхотите\b|\bмогу\b"
                         r"|\b(?:когда вы|как только вы|после того как вы|when you|once you|after you|cuando me|cuando nos"
                         r"|cuando tú|una vez que me|una vez que nos)\b"
                         # Telling the PERSON to try later ("try again in a few minutes", what gateway's own "GPU: busy" asks for).
                         r"|(?:^|\b(?:please|you can|you could|you may|just)\s+)(?:try|ask) (?:it |me )?(?:again|later)\b|\bprob[aá] (?:de nuevo|otra vez|más tarde|mas tarde|en)\b"
                         r"|\bintent[aá](?:lo)? (?:de nuevo|otra vez|más tarde|mas tarde|en)\b|\bvolv[eé] a (?:probar|intentar|pedir)"
                         r"|\bvuelve a (?:probar|intentar|pedir)|\bпопробуйте\b|\bпопробуй\b|\btente (?:de novo|novamente|mais tarde|em)\b")

# A promise that waits on the PERSON is not a promise to act now ("I'll send it as soon as you confirm"). The conditional word may
# sit anywhere in the sentence; it only excludes the sentence when the clause after it names the person (second person, or a
# Spanish/Russian second-person form). A clause about the assistant's own work ("I'll send the link once I find it") stays an
# announcement. Spanish subjunctives are ambiguous between persons, so only explicit markers and common second-person forms count.
_ANN_COND_EN = r"\b(?:as soon as|after|until|once|when|whenever|if|unless)\b"
_ANN_COND_ES = r"\b(?:cuando|en cuanto|apenas|después de que|despues de que|una vez que|mientras no|si)\b"
_ANN_COND_RU = r"\b(?:когда|как только|после того как|пока не|если)\b"
_ANN_PERSON_EN = r"\b(?:you|your|you're|you'll|you've|yours|they|them|the (?:person|user))\b"
_ANN_PERSON_ES = (r"\b(?:tú|usted|ustedes|vos|me|te|nos|tu|tus|su|sus|tengas|puedas|quieras|estés|estes|digas|pases|confirmes"
                  r"|envíes|envies|mandes|respondas|indiques|elijas|decidas|avises|apruebes|autorices|subas|compartas|adjuntes"
                  r"|sepas|vuelvas|termines|tengan|puedan|quieran|digan|pasen|confirmen)\b")
_ANN_PERSON_RU = r"\b(?:вы|ты|вам|тебе|вас|тебя|ваш\w*|твой|твою|твои|твое)\b|\b\w{2,}(?:ешь|ете|ишь|ите)\b"

# --- rule 3, unchecked outcomes: picture delivered / GPU state stated, without the command that would tell -------------------------
# ONE table for the whole rule (es/en/ru/pt). Text is lowercased and yo-normalized first (_ann_norm).
_ANN_OUTCOME = {
    # A gateway subcommand in a tool call's arguments: `gateway image ...`, `gateway.py gpu`, subprocess list ["gateway", "image"].
    "gateway_cmd": r"(?<![\w.-])gateway(?:\.py)?(?:[\"']\s*,\s*[\"']|\s+)(?:--?[\w-]+\s+)*[a-z][a-z-]+",
    "picture_noun": (r"\b(?:image|images|picture|pictures|photo|photos|pic|drawing|illustration|imagen|imágenes|imagenes|foto|fotos"
                     r"|dibujo|ilustración|ilustracion|imagem|imagens|desenho|ilustração|картинк\w*|изображени\w*|фото\w*|рисун\w*"
                     r"|иллюстраци\w*)\b"),
    # "here it is" and its kin: a picture claim only when the turn is about a picture (noun in the reply or the person's message,
    # or `gateway image` ran this turn).
    "deliver_bare": (r"^(?:(?:ok|okay|done|great|listo|lista|bueno|dale|готово|хорошо|pronto|feito)[,!.:]?\s+)*(?:here it is|here you go"
                     r"|here you are|there you go|ahí te va|ahi te va|aquí está|aqui esta|aquí la tienes|aqui la tienes|aquí tienes"
                     r"|aqui tienes|acá está|aca esta|acá la tenés|aca la tenes|acá tenés|aca tenes|ahí la tenés|ahi la tenes|ahí tienes"
                     r"|te la (?:generé|genere|hice|dejo)|aqui vai|aqui está ela|segue a imagem|segue|вот(?: она| он| ваш\w*| тво\w*)?"
                     r"|держи(?:те)?)\b"),
    # First-person "made the picture": needs a picture noun in the same sentence.
    "deliver_made": (r"\b(?:i|we)(?:'ve| have)? (?:just |already )?(?:generated|made|created|drew|drawn|edited|rendered)\b"
                     r"|\b(?:generé|genere|hice|creé|cree|dibujé|dibuje|edité|edite)\b|\b(?:gerei|fiz|criei|desenhei|editei)\b"
                     r"|\b(?:сгенерировал\w*|нарисовал\w*|сделал\w*|создал\w*|отредактировал\w*)\b"),
    # A stated GPU / GPU-machine state.
    "gpu_state": (r"\b(?:gpu|graphics card|video card|tarjeta gráfica|tarjeta grafica|placa de video|placa gráfica|placa de vídeo"
                  r"|видеокарт\w*|гпу)\b[^.!?\n]{0,30}\b(?:busy|occupied|in use|ocupad[ao]|en uso|em uso|занят[аоы]?)\b"
                  r"|\b(?:machine|server|computer|host|máquina|maquina|servidor|computadora|ordenador|машина|компьютер|сервер)\b"
                  r"[^.!?\n]{0,30}\b(?:is off|turned off|powered off|asleep|sleeping|apagad[ao]|dormid[ao]|desligad[ao]"
                  r"|выключен[аоы]?|спит)\b"),
    # A sentence that asks, or only supposes, states nothing.
    "not_a_claim": r"\b(?:if|whether|unless|in case|si|en caso|если|ли|caso)\b|^se\b",
    # "I did not make the picture" is not a claim that it was made (checked for the "made" phrases only).
    "negation": r"\b(?:no|not|never|nunca|não|nao|не|нет|ни)\b|n't\b",
    # Tools that deliver a file themselves (a picture claim then needs no MEDIA line in the reply).
    "media_tools": ("send_message",),
}

# --- rule 4, a later delivery promised where nothing can come later (es/en/ru/pt, lowercased and yo-normalized) ---------------------
_ANN_LATER = {
    # A tool result that says this session cannot send a completion notice (Hermes's terminal tool, background=true on the API).
    "unsupported": r"\bnotify_unsupported\b\W{0,4}:",
    # A notice promised: a later moment is implied by the verb itself.
    "notice": (r"\bte (?:aviso|avisaré|avisare|voy a avisar|notifico|notificaré|notificare|voy a notificar|escribo cuando"
               r"|escribiré|escribire)\b|\b(?:voy a|vamos a) (?:avisarte|notificarte|escribirte)\b|\bte va a (?:llegar|avisar)\b"
               r"|\bte (?:llegará|llegara)\b|\bya te (?:digo|cuento)\b"
               r"|\b(?:i|we)(?:'ll| will|'m going to| am going to| are going to)\s+(?:then |also |just |be sure to |make sure to )?"
               r"(?:let you know|notify you|ping you|get back to you|update you|message you|tell you|write to you|text you)\b"
               r"|\byou(?:'ll| will) (?:get|receive) (?:a )?(?:notice|notification|message|ping)\b"
               r"|(?:^|[\s,;:—–-])(?:сообщу|сообщим|дам знать|дадим знать|уведомлю|уведомим|отпишусь|отпишемся|оповещу)(?=[\s.,!…:;—–-]|$)"
               r"|(?:^|\b(?:te|lhe|eu|vos)\s+)(?:aviso|avisarei|notifico|notificarei)\b|\b(?:vou|irei) (?:te |lhe )?(?:avisar|notificar)\b"
               r"|\b(?:avisar|notificar)-(?:te|lhe)\b"),
    # A delivery promised: counts only with a later moment in the same sentence ("when it finishes", "en cuanto esté").
    "deliver": (r"\bte (?:lo |la |los |las )?(?:envío|envio|enviaré|enviare|mando|mandaré|mandare|paso|pasaré|pasare|comparto"
                r"|compartiré|compartire|subo|dejo|traigo|muestro|voy a (?:enviar|mandar|pasar|compartir|mostrar))\b"
                r"|\b(?:voy a|vamos a) (?:enviártel[oa]s?|enviartel[oa]s?|mandártel[oa]s?|mandartel[oa]s?|pasártel[oa]s?|pasartel[oa]s?"
                r"|enviarte|mandarte|pasarte|compartirte|mostrarte)\b|\b(?:lo|la) (?:envío|envio|mando|paso|subo)\b"
                r"|\b(?:i|we)(?:'ll| will|'m going to| am going to| are going to)\s+(?:then |also |just |go ahead and )?"
                r"(?:send|share|deliver|post|upload|forward|drop|attach|pass)\b|\byou(?:'ll| will) (?:get|receive|have)\b"
                r"|(?:^|[\s,;:—–-])(?:пришлю|отправлю|скину|кину|вышлю|перешлю|пришлем|отправим|скинем|вышлем|напишу|покажу)(?=[\s.,!…:;—–-]|$)"
                r"|(?:^|\b(?:te|lhe|eu)\s+)(?:envio|mando|passo|enviarei|mandarei|mostro)\b|\b(?:vou|irei) (?:te |lhe )?(?:enviar|mandar"
                r"|passar|mostrar|compartilhar)\b|\b(?:envio|mando|passo)-(?:te|lhe)\b"),
    "later": (r"\b(?:cuando|en cuanto|apenas|ni bien|al terminar|al final|una vez que|después|despues|luego|más tarde|mas tarde"
              r"|en unos minutos|en un rato|en breve|esté list[oa]|este list[oa]|quede list[oa]|termine|finalice|se complete"
              r"|when|once|as soon as|after|soon|shortly|later|in a (?:few )?(?:minutes?|moments?|bit)|(?:is|it's|are) (?:ready|done)"
              r"|finishes|finished|completes|is complete"
              r"|когда|как только|после|по готовности|по завершении|будет готов\w*|позже|скоро|через"
              r"|quando|assim que|logo que|depois|mais tarde|em (?:alguns|uns|poucos) minutos|ficar pront[oa]|estiver pront[oa]"
              r"|terminar|acabar)\b"),
    # Not a promise: a question is checked on the sentence's end; a conditional offer; a negation just before the promise.
    "conditional": r"\b(?:if|unless|in case|si|en caso|если|caso)\b|^se\b",
    "negation": r"(?:\b(?:no|not|never|nunca|não|nao|не|нет|cannot|can't|won't|couldn't|unable)\b|n't\b)(?:\s+\w+)?\s*$",  # "no te lo envío", "не сообщу"; not "no te preocupes, te aviso"
    # The promise waits on the person ("cuando me escribas, te lo mando", "once you ask, I'll send it"): that one is fine.
    "person_turn": (r"\b(?:when|once|after|as soon as)\s+you\b|\b(?:cuando|en cuanto|apenas) (?:vos |tú |tu |usted )?(?:me |nos )?"
                    r"(?:escribas|escribís|escribis|vuelvas|preguntes|pidas|digas|avises|confirmes|quieras|puedas|mandes|respondas"
                    r"|escriba|pregunte|pida|diga|vuelva)\b|\b(?:cuando|en cuanto) (?:vos|tú|usted)\b"
                    r"|\b(?:когда|как только|после того как) (?:вы|ты)\b|\bquando (?:você|voce|vc|me (?:escrever|perguntar|pedir))\b"),
    # The reply already asks the person to come back and ask: that is the right answer on the web.
    "check_back": (r"termin[oó]\s*\?|ya est[aá]\s*\?|\bescr[ií]b(?:ime|eme|íme|ame|irme|inos|enos)\b|\bpreg[uú]nta(?:me|nos)\b|\bconsult[aá]me\b"
                   r"|\b(?:volv[eé]|vuelve) a (?:escribir|preguntar)|\b(?:write|message|ask|ping|text) me\b|\bcheck back\b|\bask again\b"
                   r"|(?:is it|it's) done\s*\?|\bdone\s*\?|готово\s*\?|\bнапиш(?:ите|и)\b|\bспросите\b|\bспроси\b"
                   r"|terminou\s*\?|ficou pront[oa]\s*\?|\bme (?:escreva|escreve|pergunte|pergunta)\b|\bpergunte\b"),
}
_ANN_TIME = r"(?:сейчас|уже|теперь|прямо сейчас|пока|еще|сразу|также|тоже)"
_ANN_LEAD = r"(?:(?:хорошо|ок|окей|так|итак|ага|да|ладно|отлично|понял|поняла|ok|okay|alright|now|bien|vale|listo)[,!.]?\s+)*"
_ANN_ES_CLITIC = r"(?:me|te|se|lo|la|los|las|le|les|melo|telo|selo)?"


def _ann_compile(*pats):
    import re as _re
    return tuple(_re.compile(p) for p in pats)


_ANN_ANNOUNCE = _ann_compile(
    # let me / I'll / I'm going to + verb
    rf"\b(?:let me|let us)\s+(?:now |just |first |also |quickly |go ahead and |double[- ])*{_ANN_EN_V}",
    rf"\blet's\s+(?:now |just |first |also |quickly |double[- ])*(?:{_ANN_EN_LETS})\b",
    rf"\b(?:i(?:'ll| will|'m going to| am going to|'m about to| am about to)|we(?:'ll| will))\s+(?:now |just |first |then "
    rf"|also |quickly |go ahead and |shortly |promptly )*{_ANN_EN_V}",
    rf"\b(?:i am|i'm|we are|we're)\s+(?:now |just |currently |still |busy )*(?:{_ANN_EN_GERUNDS})\b",
    rf"\b(?:i am|i'm|we are|we're)\s+(?:right now |now |just |currently )(?:{_ANN_EN_GERUNDS_WEAK})\b",
    rf"\b(?:i am|i'm|we are|we're)\s+(?:{_ANN_EN_GERUNDS_WEAK})\b[^.!?]{{0,60}}\b(?:now|right now|shortly)\b",
    rf"^{_ANN_LEAD}(?:{_ANN_EN_GERUNDS})\b",
    rf"^{_ANN_LEAD}(?:{_ANN_EN_GERUNDS_WEAK})\b[^.!?]{{0,60}}\b(?:now|right now|shortly)\b",
    # Spanish
    rf"\b(?:voy a|vamos a|me pongo a|procedo a)\s+(?:ahora |ya |primero |también |a )*(?:{_ANN_ES_VERBS}){_ANN_ES_CLITIC}\b",
    rf"\b(?:déjame|dejame|permíteme|permiteme)\s+(?:ahora |primero |ya )*(?:{_ANN_ES_VERBS}){_ANN_ES_CLITIC}\b",
    rf"\b(?:ya|ahora|enseguida|ahorita|ahora mismo|en un momento|en breve|ya mismo)\b[^.!?]{{0,40}}\b(?:{_ANN_ES_PRESENT}"
    rf"|{_ANN_ES_PRESENT_AMBIGUOUS})\b",
    rf"\b(?:{_ANN_ES_PRESENT})\b[^.!?]{{0,40}}\b(?:ya|ahora|ahora mismo|enseguida|ahorita|en un momento|en un rato"
    rf"|en unos minutos|en un minuto|en breve|más tarde|luego)\b",
    rf"\b(?:estoy|estamos)\s+(?:ahora |ya |todavía )*(?:{_ANN_ES_GERUNDS})\b",
    rf"^{_ANN_LEAD}(?:{_ANN_ES_GERUNDS})\b",
    # Russian (text is yo-normalized)
    rf"(?:^|[\s,;:—–-])(?:{_ANN_RU_FUTURE})(?=[\s.,!…:;—–-]|$)",
    rf"(?:^{_ANN_LEAD}|\b{_ANN_TIME}\s+)(?:{_ANN_RU_PRESENT})\b",
    rf"\b(?:давай(?:те)?|позвольте|разрешите|дай(?:те)? мне)\s+(?:мне |я |еще |сейчас |сначала |теперь |пока )*"
    rf"(?:{_ANN_RU_LETS})\b",
)
_ANN_OUTCOME_RE = {k: _ann_compile(v)[0] for k, v in _ANN_OUTCOME.items() if isinstance(v, str)}
_ANN_LATER_RE = {k: _ann_compile(v)[0] for k, v in _ANN_LATER.items()}
_ANN_COND_PAIRS = tuple((_ann_compile(c)[0], _ann_compile(p)[0]) for c, p in (
    (_ANN_COND_EN, _ANN_PERSON_EN), (_ANN_COND_ES, _ANN_PERSON_ES), (_ANN_COND_RU, _ANN_PERSON_RU)))


def _ann_waits_on_person(sentence):
    """True when a conditional clause anywhere in the (normalized) sentence depends on the person."""
    for cond, person in _ANN_COND_PAIRS:
        for m in cond.finditer(sentence):
            if person.search(sentence, m.end()):
                return True
    return False


_ANN_FILLER = _ann_compile(rf"\b(?:{_ANN_EN_WAIT})\b", rf"\b(?:{_ANN_ES_WAIT})\b", rf"\b(?:{_ANN_RU_WAIT})\b")
_ANN_COLON_VERB = _ann_compile(
    rf"\b{_ANN_EN_V}", rf"\b(?:{_ANN_ES_VERBS}){_ANN_ES_CLITIC}\b",
    rf"\b(?:{_ANN_ES_PRESENT}|{_ANN_ES_PRESENT_AMBIGUOUS})\b", rf"\b(?:{_ANN_RU_FUTURE}|{_ANN_RU_PRESENT}|{_ANN_RU_LETS})\b")
_ANN_CLAIM = _ann_compile(
    rf"^{_ANN_OPEN_FILLER}(?:i|we)(?:'ve|'d| have| had)?(?: (?:just|also|now|already|successfully|then|all))*\s+(?:{_ANN_EN_DONE})\b{_ANN_EN_OBJ}",
    rf"^{_ANN_OPEN_FILLER}(?:{_ANN_EN_DONE_PARTICIPLE})\b",
    rf"^{_ANN_OPEN_FILLER}(?:yo )?(?:ya |también )?(?:{_ANN_ES_DONE})\b{_ANN_ES_OBJ}",
    rf"^{_ANN_OPEN_FILLER}(?:\w+ )?(?:{_ANN_ES_DONE_PARTICIPLE})\b",
    rf"^{_ANN_OPEN_FILLER}(?:я )?(?:уже |также )?(?:{_ANN_RU_DONE})\b{_ANN_RU_OBJ}",
    rf"^{_ANN_OPEN_FILLER}(?:все |всё )(?:я )?(?:уже )?(?:{_ANN_RU_DONE})\b",
    rf"^{_ANN_OPEN_FILLER}(?:\w+ )?(?:{_ANN_RU_DONE_PARTICIPLE})\b",
)


def _ann_norm(s):
    return s.lower().replace("’", "'").replace("‘", "'").replace("ё", "е")


def _ann_signal(cat, n=1, **small):  # aibridge-patch: announced_action_retry
    """One early-alert line {"ts","cat","n"[,"k"],"src"} (a copy of router.signal(): early_signals_selftest.py keeps them in step).
    Only a known category and a short [a-z0-9_] enum are written, O_NOFOLLOW + O_APPEND, 40 lines a minute at most. Never raises."""
    import json as _json, os as _os, re as _re, time as _time
    try:
        now = _time.time()
        _ANN_SIG_RECENT[:] = [t for t in _ANN_SIG_RECENT if now - t < 60]
        if cat not in ("nudge", "nudge_ignored") or len(_ANN_SIG_RECENT) >= 40:
            return False
        rec = {"ts": int(now), "cat": cat, "n": max(1, min(int(n), 20))}
        if isinstance(small.get("k"), str) and _re.match(r"^[a-z0-9_]{1,16}$", small["k"]):
            rec["k"] = small["k"]
        rec["src"] = "patch"
        try:
            if _os.lstat(_ANN_SIGNALS).st_size > 200000:
                _os.replace(_ANN_SIGNALS, _ANN_SIGNALS[:-6] + ".1.jsonl")
        except OSError:
            pass
        fd = _os.open(_ANN_SIGNALS, _os.O_WRONLY | _os.O_APPEND | _os.O_CREAT | _os.O_NOFOLLOW, 0o644)
        try:
            _os.fchmod(fd, 0o644)
            _os.write(fd, (_json.dumps(rec, separators=(",", ":")) + "\n").encode())
        finally:
            _os.close(fd)
        _ANN_SIG_RECENT.append(now)
        return True
    except Exception:
        return False


def _ann_verdict(kind, nudged):  # aibridge-patch: announced_action_retry
    """The verdict of _announced_action. A turn that already carried its one nudge is not nudged again: the reply ends with the
    promise, and that is an early-alert signal of its own (the model ignored the re-prompt)."""
    if nudged:
        _ann_signal("nudge_ignored")
        return None
    return kind


def _announced_background(agent):  # aibridge-patch: announced_action_retry
    """True for a background review / curator / cron fork: nobody waits on its reply, so it is never re-prompted."""
    return (getattr(agent, "_memory_write_origin", "assistant_tool") != "assistant_tool"
            or bool(getattr(agent, "_turn_origin", None))
            or getattr(agent, "platform", None) in ("cron", "curator"))


def _ann_turn(messages, nudge_texts=()):  # aibridge-patch: announced_action_retry
    """(nudged, tools, rows, user_text) of the current turn: whether it already carried its one nudge, how many tool rows it has,
    its rows after the person's message (oldest first) and that message's text."""
    nudged, tools, rows, user_text = False, 0, [], ""
    for m in reversed(messages or ()):
        if not isinstance(m, dict):
            continue
        if m.get(_ANN_FLAG):
            nudged = True
        # The turn starts at the last user row that is not retry scaffolding.
        if m.get("role") == "user" and not m.get("_dropped_toolcall_nudge") and m.get("content") not in nudge_texts:
            c = m.get("content")
            user_text = c if isinstance(c, str) else " ".join(
                str(p.get("text") or "") for p in (c or ()) if isinstance(p, dict)) if isinstance(c, list) else ""
            break
        rows.append(m)
        if m.get("role") == "tool" or (m.get("role") == "assistant" and m.get("tool_calls")):
            tools += 1
    rows.reverse()
    return nudged, tools, rows, user_text


def _ann_strings(value, depth=0):  # aibridge-patch: announced_action_retry
    """Every string inside a tool call's arguments (JSON strings are opened, so a tool_call wrapper's inner call is read too)."""
    import json as _json
    if depth > 6:
        return []
    if isinstance(value, str):
        v = value.strip()
        if v[:1] in ("{", "["):
            try:
                return _ann_strings(_json.loads(v), depth + 1)
            except ValueError:
                pass
        return [value]
    if isinstance(value, dict):
        return [x for k, v in value.items() for x in _ann_strings(k, depth + 1) + _ann_strings(v, depth + 1)]
    if isinstance(value, (list, tuple)):
        return [x for v in value for x in _ann_strings(v, depth + 1)]
    return []


def _ann_call_ran(result):  # aibridge-patch: announced_action_retry
    """False only when a tool's result is a bare error object (the call was refused before it ran: a failed tool_call wrapper,
    a scope or guard block); any other result, or none, counts as run."""
    import json as _json
    if not isinstance(result, str) or not result.strip().startswith("{"):
        return True
    try:
        obj = _json.loads(result)
    except ValueError:
        return True
    return not (isinstance(obj, dict) and "error" in obj
                and not any(k in obj for k in ("output", "stdout", "exit_code", "returncode", "status", "result")))


def _ann_outcome(text, rows, user_text):  # aibridge-patch: announced_action_retry
    """"gpu_claim" / "picture_claim" when the reply states an outcome nothing in this turn produced (rule 3), else None."""
    import re as _re
    R = _ANN_OUTCOME_RE
    results = {m.get("tool_call_id"): m.get("content") for m in rows if m.get("role") == "tool"}
    gateway_ran = picture_ran = media_sent = False
    tool_text = " ".join(_ann_norm(str(m.get("content") or "")) for m in rows if m.get("role") == "tool")
    for m in rows:
        for tc in (m.get("tool_calls") or ()) if m.get("role") == "assistant" else ():
            fn = tc.get("function") if isinstance(tc, dict) else getattr(tc, "function", None)
            name = (fn.get("name") if isinstance(fn, dict) else getattr(fn, "name", "")) or ""
            args = (fn.get("arguments") if isinstance(fn, dict) else getattr(fn, "arguments", "")) or ""
            leaves = _ann_strings(args)
            if name in _ANN_OUTCOME["media_tools"] or any("MEDIA:" in x for x in leaves):
                media_sent = True
            cmds = [mm.group(0).lower() for x in leaves for mm in R["gateway_cmd"].finditer(x)]
            tc_id = tc.get("id") if isinstance(tc, dict) else getattr(tc, "id", None)
            if cmds and _ann_call_ran(results.get(tc_id)):
                gateway_ran = True
                picture_ran = picture_ran or any(_re.search(r"\b(?:image|imagen|picture)$", c) for c in cmds)
    prose = _re.sub(r"```.*?(?:```|$)", "", text[-20000:], flags=_re.S)
    body = _re.sub(_ANN_QUOTED, " ", _ann_norm(prose))
    sentences = []
    for line in body.splitlines():
        if not line.strip() or line.lstrip().startswith(">"):
            continue
        for raw in _re.split(r"(?<=[.!?…])\s+", line):
            s = _re.sub(r"^[\s*_`~#•¡¿-]+|^\d+[.)]\s+", "", raw)
            s = _re.sub(r"^[☀-➿\U0001f300-\U0001faff️\s¡¿]+", "", s).strip()
            s_core = _re.sub(r"[\s☀-➿\U0001f300-\U0001faff️*_`~)\]\"'»”]+$", "", s)
            if s and not s_core.endswith(("?", "？")) and not R["not_a_claim"].search(s):
                sentences.append(s)
    # A picture said to be here (or made) with no file: no MEDIA line in the reply and nothing sent by a tool this turn.
    if not _re.search(_ANN_MEDIA_LINE, text) and "```" not in text and not media_sent and not _re.search(_ANN_NARRATIVE, body):
        # "Вот…" / "aquí tienes…" / "segue…" open all kinds of answers ("Вот что я нашёл", "Aquí tienes los requisitos:"): they
        # claim a picture only when a picture is what this turn is about (gateway image ran, or the person asked with a picture
        # word) or the sentence itself names one, and never when the sentence introduces a list (ends with ":"). A picture word
        # elsewhere in the reply is not enough: on 2026-12-02 a reply about an art magazine's submission rules was re-prompted
        # three times in a row and the person got an English "No picture was made" instead of their answer.
        # A long answer ("Вот что известно…" opening 4,000 characters about a news story) is not a delivery either, even when
        # a long pasted message from the person holds the word "image" somewhere (2026-12-03, re-prompted, and the model then
        # told the person about the note): past _ANN_LONG_REPLY characters of prose only a `gateway image` run this turn makes
        # "here it is" a picture claim. A first-person "I made the picture" still counts at any length.
        short = len(prose.strip()) <= _ANN_LONG_REPLY
        context = picture_ran or (short and bool(R["picture_noun"].search(_ann_norm(user_text or ""))))
        for s in sentences:
            if (R["deliver_bare"].search(s) and not s.rstrip(" *_`~)]\"'»”").endswith(":")
                    and (context or (short and R["picture_noun"].search(s)))):
                return "picture_claim"
            if R["picture_noun"].search(s) and R["deliver_made"].search(s) and not R["negation"].search(s):
                return "picture_claim"
    # A GPU / machine state with no gateway command run this turn, no tool output that speaks of it, not the person's own words.
    if not gateway_ran and not R["gpu_state"].search(tool_text) and not R["gpu_state"].search(_ann_norm(user_text or "")):
        if any(R["gpu_state"].search(s) for s in sentences):
            return "gpu_claim"
    return None


def _ann_later_promise(text, rows):  # aibridge-patch: announced_action_retry
    """Rule 4, only in a turn where a tool result carried notify_unsupported (nothing can be sent after the turn): "later_promise"
    when the reply promises a later delivery or notice, "check_back" when it asks the person to come back and ask (the right
    answer there, which rules 1-2 must not nudge either: "write me 'done?' in 2 minutes and I'll send it"), else None."""
    import re as _re
    R = _ANN_LATER_RE
    if not any(m.get("role") == "tool" and R["unsupported"].search(str(m.get("content") or "")) for m in rows):
        return None
    prose = _ann_norm(_re.sub(r"```.*?(?:```|$)", "", text[-20000:], flags=_re.S))
    if R["check_back"].search(prose):  # quotes kept: «готово?» is the very word asked for
        return "check_back"
    body = _re.sub(_ANN_QUOTED, " ", prose)
    for line in body.splitlines():
        if not line.strip() or line.lstrip().startswith(">"):
            continue
        for raw in _re.split(r"(?<=[.!?…])\s+", line):
            s = _re.sub(r"^[\s*_`~#•¡¿-]+|^\d+[.)]\s+", "", raw)
            s = _re.sub(r"^[☀-➿\U0001f300-\U0001faff️\s¡¿]+", "", s).strip()
            s_core = _re.sub(r"[\s☀-➿\U0001f300-\U0001faff️*_`~)\]\"'»”]+$", "", s)
            if not s or s_core.endswith(("?", "？")) or R["conditional"].search(s) or R["person_turn"].search(s):
                continue
            hits = [m for m in R["notice"].finditer(s)]
            if R["later"].search(s):
                hits += [m for m in R["deliver"].finditer(s)]
            for m in hits:
                if not R["negation"].search(s[:m.start()]):
                    return "later_promise"
    return None


def _announced_action(text, agent, messages, nudge_texts=()):  # aibridge-patch: announced_action_retry
    """"announce" / "claim" / "gpu_claim" / "picture_claim" / "later_promise" when a plain-text final answer should be re-prompted
    (see the patch docstring), else None."""
    import re as _re
    if not isinstance(text, str) or not text.strip() or not getattr(agent, "valid_tool_names", None):
        return None
    if not getattr(agent, "_stall_guards", True) or _announced_background(agent):
        return None
    nudged, tools, rows, user_text = _ann_turn(messages, nudge_texts)
    # Rule 3 first: a trailing question ("want me to try later?") does not make an unchecked "the GPU is busy" true.
    outcome = _ann_outcome(text, rows, user_text)
    if outcome:
        return _ann_verdict(outcome, nudged)
    # Rule 4 next: "I'll send it when it's done" also reads as an announcement, but here a tool did run and the problem is that
    # nothing can come later; its own nudge says so.
    later = _ann_later_promise(text, rows)
    if later == "later_promise":
        return _ann_verdict(later, nudged)
    if later == "check_back":
        return None
    tail_text = text[-20000:]
    prose = _re.sub(r"```.*?(?:```|$)", "", tail_text, flags=_re.S)
    lines = [ln for ln in prose.splitlines() if ln.strip()]
    if not lines:
        return None
    last = lines[-1].strip()
    # Tail without markdown marks, trailing emoji and closing quotes: the shape of the last sentence is judged on this.
    core = _re.sub(r"[\s☀-➿\U0001f300-\U0001faff️*_`~)\]\"'»”]+$", "", last)
    if core.endswith(("?", "？")):
        return None
    has_code = "```" in tail_text
    ends_in_code = tail_text.rstrip().endswith("```") or tail_text.count("```") % 2 == 1
    if not ends_in_code and not _re.match(r"^\s*(?:[-*•]\s|[#|]|\d+[.)]\s)", last):
        sentences = [s for s in _re.split(r"(?<=[.!?…:])\s+", _re.sub(r"^[\s>*_`~#-]+", "", core)) if s.strip()]
        sent = _ann_norm(sentences[-1]) if sentences else ""
        sent_plain = _re.sub(r"[^\w\s]+$", "", sent).strip()
        if (sent_plain and len(sent_plain) <= 300 and not _re.search(_ANN_NOT_ANNOUNCEMENT, sent_plain)
                and not _ann_waits_on_person(sent_plain)):
            if any(p.search(sent_plain) for p in _ANN_ANNOUNCE):
                return _ann_verdict("announce", nudged)
            if len(sent_plain) <= _ANN_FILLER_MAX and any(p.search(sent_plain) for p in _ANN_FILLER):
                return _ann_verdict("announce", nudged)
            if sent.endswith(":") and any(p.search(sent_plain) for p in _ANN_COLON_VERB):
                return _ann_verdict("announce", nudged)
    if tools == 0 and not has_code and len(prose.strip()) <= _ANN_CLAIM_MAX:
        body = _ann_norm(prose)
        if _re.search(_ANN_DRAFT, body, _re.M) or _re.search(_ANN_NARRATIVE, body):
            return None
        body = _re.sub(_ANN_QUOTED, " ", body)
        body_lines = [ln for ln in body.splitlines() if ln.strip() and not ln.lstrip().startswith(">")]
        bullet = _re.compile(r"^\s*(?:[-*•]\s|\d+[.)]\s)")
        bullets_count = _re.search(_ANN_LIST_CONTEXT, " ".join(ln for ln in body_lines if not bullet.match(ln))) is not None
        for line in body_lines:
            if bullet.match(line) and not bullets_count:
                continue
            for raw in _re.split(r"(?<=[.!?…])\s+", line):
                s = _re.sub(r"^[\s>*_`~#•-]+|^\d+[.)]\s+", "", raw)
                s = _re.sub(r"^[☀-➿\U0001f300-\U0001faff️\s]+", "", s)
                if s and not _re.search(_ANN_NOT_ANNOUNCEMENT, s) and any(p.search(s) for p in _ANN_CLAIM):
                    return _ann_verdict("claim", nudged)
    return None


def _announced_action_nudge(kind):  # aibridge-patch: announced_action_retry
    # The model answered the note itself in English on 2026-12-02 ("No picture was made...") and the person lost their answer:
    # every nudge ends by saying who the reply is for.
    return _announced_action_nudge_body(kind) + (
        " Then write your whole reply again for the person: answer their last message in full, in their language. This note "
        "is not from them: do not answer it, quote it or mention it.")


def _announced_action_nudge_body(kind):  # aibridge-patch: announced_action_retry
    if kind == "later_promise":
        return ("Your previous reply promised to send the result or to tell the person later, but this session cannot send "
                "anything after the turn ends (the background command's result said notify_unsupported): no notice will ever "
                "arrive and the person would wait for nothing. Rewrite the reply: say what is running and roughly how long it "
                "takes, and ask the person to write \"¿terminó?\" (in their language: \"done?\", \"готово?\", \"terminou?\") "
                "after that time; their next message lets you check it with process_manage (poll / log) and send the result. If "
                "it takes only a minute or two, you may instead wait for it now with process_manage(action='wait') and a long "
                "timeout, then send the result in this turn. Do not promise to send or to notify later.")
    if kind == "gpu_claim":
        return ("Your previous reply stated the state of the GPU or of the GPU machine (busy, off, asleep), but no gateway command "
                "ran in this turn, so that state was not checked: you have not run anything. Either run it now (gateway image "
                "... for the picture, or gateway gpu to see the state) and answer from its output, or tell the person plainly "
                "that you have not tried yet. Do not state a result you did not get from a command in this turn.")
    if kind == "picture_claim":
        return ("Your previous reply said a picture is here or was made, but it carries no MEDIA: line and no tool sent a file, "
                "so the person gets no picture. If a gateway command in this turn printed a file path, put MEDIA:<that path> on "
                "its own line. If you have not run gateway image yet, run it now. If no picture was made (not run, the GPU was "
                "busy, an error), say so plainly and do not write \"here it is\". If your reply was not about a picture at all, keep its content and only "
                "drop the \"here it is\" wording. Never write the word MEDIA anywhere else than on a MEDIA:<path> line.")
    said = "announced an action" if kind == "announce" else "said that work was done"
    return (f"Your previous reply {said}, but no tool ran in this turn, so nothing was actually done and the turn would end "
            "with the person waiting. Do it now with the tool and answer from its result, or tell the person plainly what "
            "could not be done. Do not promise later work unless a background job is actually started or an aviso is set (gateway aviso, its id).")


'''

CALL_SITE = '''    # An announced action (or a claimed one) with no tool call in the turn, or an image/GPU outcome no command in the turn produced:
    # one re-prompt per turn, same path as above.
    _announced = None if assistant_message.tool_calls or finish_reason in ("length", "tool_calls") else _announced_action(final_response, agent, messages, (_CODEX_ACK_CONTINUATION_NUDGE, _DEGENERATE_FINAL_NUDGE))  # aibridge-patch: announced_action_retry
    if _announced and getattr(agent, "_dropped_toolcall_retries", 0) < 3:
        agent._dropped_toolcall_retries = getattr(agent, "_dropped_toolcall_retries", 0) + 1
        logger.warning(
            "reply %s — re-prompting (model=%s provider=%s)",
            {"announce": "announced an action", "claim": "claimed finished work", "gpu_claim": "stated an unchecked GPU state",
             "picture_claim": "claimed a picture it did not attach",
             "later_promise": "promised a later delivery no notice can bring"}.get(_announced, _announced), agent.model, agent.provider,
        )
        _ann_signal("nudge", k=_announced)
        final_msg["_dropped_toolcall_nudge"] = True
        final_msg[_ANN_FLAG] = True
        append_message(messages, final_msg)
        append_message(messages, {
            "role": "user",
            "content": _announced_action_nudge(_announced),
            "_dropped_toolcall_nudge": True,
            _ANN_FLAG: True,
        })
        agent._session_messages = messages
        final_response = None
        return _verdict("continue")

'''

ANCHOR = '''    # Genuine turn end (no dropped-tool-call mismatch): clear stall budget.
    agent._dropped_toolcall_retries = 0
'''


def main(path: str) -> None:
    src = open(path, encoding="utf-8").read()
    if MARK in src:
        print("already patched, nothing to do")
        return
    if PREREQ not in src:
        sys.exit("patch failed: text_tool_call_retry must be applied first")
    src = replace_once(src, "@dataclass\nclass FinalResponseVerdict:", HELPER + "@dataclass\nclass FinalResponseVerdict:",
                       "helper insertion point")
    src = replace_once(src, ANCHOR, CALL_SITE + ANCHOR, "genuine turn end anchor")
    open(path, "w", encoding="utf-8").write(src)
    print("patched", path)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(sys.argv[1])
