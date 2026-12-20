# Tu Hermes: manual de bienvenida

## 1. Qué es y cómo hablarle

Hermes es tu asistente personal. Es solo tuyo: tiene su propio espacio, sus propias memorias y sus propios archivos.

Lo usás por Telegram y también por un chat web. Escribile como a una persona. Podés mandarle texto, audios, fotos, videos, archivos y tu ubicación (en Telegram: el clip → Ubicación).

Mientras trabaja, podés seguir escribiendo; nada se pierde. Si algo se pierde, contalo con `/feedback`.

## 2. Qué puede hacer

**Lo básico, siempre prendido:**

- navegar por internet y leer páginas
- bajar videos, audios y archivos desde un enlace, y trabajar con YouTube
- entender tus notas de voz, y contestarte con un audio si se lo pedís
- consultas simples: clima, dólar, feriados, noticias
- mapas, lugares y recorridos

**Grupos que se prenden cuando vos querés.** Al principio solo está lo básico. Si pedís algo que no está, Hermes te dice qué grupo hace falta y te pregunta. Nunca prende uno solo.

- `editing`: editar y convertir video, audio e imágenes; entender un video; identificar canciones.
- `world`: reconocer la canción que suena en un video o una nota de voz (con tu propia clave de ACRCloud). Los mapas y el clima ya vienen siempre.
- `digest`: cada mañana, lo importante de los canales de Telegram, blogs y noticias que seguís, con los avisos urgentes primero.
- `creative`: generar imágenes, infografías, diagramas, animaciones, música y GIFs.
- `jobs`: buscar y evaluar ofertas, adaptar tu CV, seguir postulaciones.
- `budget`: impuestos, servicios y gastos del día a día en Argentina; seguimiento de precios.
- `office`: PDF (leerlos y armarlos), Word, Excel, PowerPoint, reuniones, correo, Google Workspace y similares.
- `research`: papers, citas con fuente, wiki propia, seguimiento de competidores y de X.
- `programming`: agentes de código, revisión, pruebas, GitHub.
- `qr`: leer y crear códigos QR y de barras desde fotos o videos.
- `security`: buscar virus en un archivo bajado o enviado: si figura como amenaza conocida (solo viaja el hash; la segunda lista pide tu propia clave gratis de abuse.ch, opcional) y un análisis del contenido en este servidor (de segundos a unos minutos; el archivo no sale de acá).
- `electricity`: obras eléctricas en Argentina: normas, cálculos, tableros, seguridad y planos; revisa la foto de un tablero.
- `vehicles`: tu auto en Argentina: tránsito y señales, multas, TelePASE, seguro, papeles y VTV, viajes, mantenimiento.
- `website`: editar y publicar tu sitio web, solo donde está configurado.
- `sysadmin`: cuidar tus sitios y servidores: qué ve cualquiera de tu sitio, aviso antes de que venza una clave, consejos que citan la guía de seguridad. Red y Proxmox donde está configurado.
- `machines`: una máquina remota con crédito: ver su estado y su pantalla. Encenderla, entrar y soltarla lo hacés vos con `/machine on`, `/machine enter` y `/machine off`. Solo donde el administrador te dio una cuenta.
- `team`: dejarle una tarea a otro de tus bots en un tablero de Gitea y ver las que te dejaron. Solo viaja el texto, y el administrador puede leerlo. Solo donde él lo configuró.
- `idle`: bocetos y pruebas en cola para los ratos libres, sin interrumpir a nadie. Solo si el administrador lo activó.
- `broadcast`: tu canal de Telegram. El bot redacta los posts y vos los aprobás desde tu chat con `/publicar NÚMERO CÓDIGO` (el código te llega solo a vos); recién entonces salen. Solo donde el administrador configuró el canal.
- `place`: tu propia PC de juegos por streaming: abrir un juego por su nombre, ver cuándo está lista para entrar, congelarla o apagarla. Solo donde el administrador te la dio.

Para ver la lista: `/settings packs`. Para prender uno: `/settings packs on NOMBRE`. Para apagarlo: `/settings packs off NOMBRE`. Se aplica en la próxima conversación, o sea con `/new`.

Seguir canales o noticias es un módulo, no un grupo: pedíselo con palabras; Hermes lo gestiona con el administrador.

Menos grupos prendidos lo hace más liviano. Prendé solo lo que usás.

## 3. Comandos

Las palabras de los argumentos se pueden escribir en español, inglés o ruso. Los nombres anteriores — /estado, /dormir, /idioma, /voz, /avisos, /opinion, /compartir, /trabajos, /parar, /retomar, /archivos, /paquetes, /paquete — siguen funcionando.

Estos comandos son de Telegram. En el chat web casi ninguno corre: mirá la sección 4.

**En el menú «/»**

- `/new`: empieza una conversación nueva. Tus memorias quedan.
- `/stop`: frena la respuesta actual.
- `/sleep`: se apaga de verdad. Si hay trabajo, te pregunta: `/sleep now` (también `ya`), `/sleep later` (`luego`) o `/sleep cancel` (`cancelar`).
- `/health`: qué anda ahora y dónde corre cada cosa.
- `/settings`: tus preferencias (ver abajo).
- `/manual [full]`: este manual, en el chat.
- `/feedback`: todo lo que le pedís al sistema para que mejore (ver más abajo).
- `/help`: la ayuda.

**Ajustes: `/settings`**

- `/settings`: muestra idioma, voz, avisos y el nivel de feedback.
- `/settings language es|ru|en|auto`: en qué idioma te contesta.
- `/settings voice [nombre]`: con qué voz te manda los audios.
- `/settings listen auto|es|ru|en`: el idioma de los audios que le mandás (auto lo detecta; fijá uno si te entiende mal).
- `/settings alerts daily|new|off`: avisos de ofertas de trabajo.
- `/settings packs`: tus grupos activos. `/settings packs on NOMBRE` o `off NOMBRE`: prender o apagar uno.
- `/settings feedback none|usage|all`: qué compartís con el administrador (ver más abajo).

**Trabajos (fuera del menú)**

- `/jobs`: qué corre, qué espera en la cola y qué terminó o se cortó (`/jobs all`: todo lo guardado), y cómo van los subtítulos.
- `/jobs stop [filtro]`: frena las descargas (`/jobs stop subs` solo subtítulos).
- `/jobs resume`: sigue con los subtítulos de los canales ya empezados.
- `/files TEXTO`: busca un archivo que mandaste o que se bajó, aunque ya no esté.

**De Hermes**

- `/btw PREGUNTA`: una pregunta al margen, sin cortar lo que está haciendo.
- `/retry`: vuelve a intentar con tu último mensaje.
- `/undo [N]`: deshace tus últimos N mensajes (1 si no decís cuántos).
- `/model`: elegir otro modelo para esta conversación.
- `/commands`: la lista completa de comandos (incluye muchos técnicos).

## 4. Telegram y web: qué anda dónde

Es el mismo Hermes en los dos lados, con tus memorias y tus archivos. Algunas cosas solo andan en uno:

| Qué | Telegram | Chat web |
|---|---|---|
| Mandarle notas de voz | sí, las pasa a texto | sí: el micrófono dicta |
| Que te conteste con voz | te manda un audio si se lo pedís | botón para escuchar cada respuesta, modo llamada, o un audio si se lo pedís |
| Fotos, videos y archivos | sí | sí; lo que arma te llega como enlace |
| Recordatorios («te aviso a las 18») | sí | llegan por Telegram; sin Telegram no puede escribirte por su cuenta |
| Aviso de que se durmió (💤) | sí | no: al volver, la página de espera muestra que se está despertando |
| «Hace rato que no hablamos» y el resumen nocturno de ofertas | te llegan solos | el primero al abrir la página; el resumen, al principio de su próxima respuesta |
| Votar respuestas 👍/👎 | reaccioná a la respuesta | pulgares debajo de la respuesta |
| Comandos con `/` | todos | solo `/feedback data`; lo demás, pedíselo con palabras o usá los botones de la página |
| Autorizar `/produccion` o `/publicar` | sí | no: solo por Telegram |
| Escritorios y juegos (`/lugar`, `/machine`) | donde están configurados | se abren desde su propia página, que tiene su «Guía» |
| Despertarlo | tu primer mensaje | abrir la página o mandar un mensaje; la página te dice cuánto falta |

- ¿Solo Telegram? Ignorá la columna web: todos los comandos con `/` andan ahí.
- En los dos lados la respuesta llega entera, al final. Si querés ir viendo qué hace mientras trabaja, pedile el nivel de detalle «detallado»; se aplica la próxima vez que despierta.
- En la web, las fotos de un chat viajan de nuevo con cada mensaje. Si un chat tiene muchas y aparece «Request body too large», seguí en un chat nuevo.

## 5. Tus claves

Algunos servicios piden una clave personal: una llave que te da cada servicio, casi siempre gratis. Cada persona consigue y paga las suyas.

- Las cargás en la página **Tus claves** o, si no tenés esa página, dándoselas al administrador, que las carga sin pasar por el chat.
- **Nunca pegues una clave en el chat.** Va en esa página.
- Solo tu Hermes la usa; el administrador no la usa ni la comparte.
- Podés borrarla cuando quieras.
- Si el administrador configuró una clave compartida, algunos modelos gratis pueden usarla cuando no cargaste una propia.

Sin claves opcionales todo anda igual, con menos extras. Para chatear hace falta al menos una clave de IA: la tuya o, donde el administrador la ofrece, una compartida del servidor. `/health` te muestra qué funciona ahora.

## 6. Qué comparte y con quién

**Con quién pasan tus mensajes**

- La empresa que corre el modelo de IA que te contesta procesa lo que le escribís. Con modelos gratis, algunos proveedores pueden guardar y usar lo que mandás para entrenar.
- Las notas de voz las convierte en texto un servicio de voz.
- Las fotos las describe primero otro modelo.

**Mientras el servicio está en prueba (testers)**

Si sos uno de los testers, desde el día en que se dio de alta tu bot:

- Una IA revisa tus conversaciones para encontrar fallas y mejorar el asistente. Puede ser de Anthropic (Claude), OpenAI (ChatGPT), Google (Gemini) o NVIDIA.
- No guarda, no copia, no vende ni cede lo que lee. Solo salen conclusiones anónimas de uso, por ejemplo «las notas de voz en ruso a veces se transcriben mal».
- Son dos cosas distintas. Para contestarte, tus mensajes van al modelo que toque: primero la máquina de casa si está prendida, después los servicios en la nube en orden, o el modelo que elegiste con `/model`. La revisión para mejorar va aparte.
- Si no querés que se revise, usá `/feedback data none`: quedás fuera de toda revisión.

**Con el administrador: `/feedback data`**

Con `/feedback` solo ves tu nivel actual y las formas de cambiarlo. Podés cambiarlo cuando quieras (es lo mismo que `/settings feedback`):

- `/feedback data none` (en español `nada`): el administrador no mira cómo lo usás para mejorarlo, ni siquiera conteos. El servidor igual guarda los registros técnicos que necesita para funcionar, sin el texto de tus conversaciones.
- `/feedback data usage` (`uso`; el nivel por defecto): puede ver qué herramientas se usaron, cuántas veces, errores, tiempos y qué modelo contestó. Nunca el texto de tus mensajes ni el contenido de tus archivos.
- `/feedback data all` (`todo`): puede leer la conversación para encontrar qué falló, solo para mejorar el asistente. Las claves y los textos largos que parecen secretos se tapan en lo que lee.

Los niveles también se aceptan en inglés o ruso (`none|usage|all`, `ничего|использование|всё`). El administrador es quien maneja el servidor. Estos niveles son un acuerdo sobre qué mira, no una barrera técnica.

## 7. Cómo opinar

- **👍 o 👎 a una respuesta.** En Telegram, reaccioná al mensaje (también valen ❤️, 🔥 o 👏 como buena, y 💩, 🤮 o 😡 como mala). En el chat web, tocá el pulgar que aparece debajo de la respuesta; en la compu, en las respuestas anteriores aparece al pasar el mouse.
- Para qué sirve: el voto cuenta para el modelo que escribió esa respuesta, y con eso se elige qué modelos usar primero y qué hay que mejorar. Solo viaja el voto, nunca el texto. Es opcional; si sacás la reacción, el voto se anula. Con `/feedback data none` no se cuenta.
- En Telegram el voto va al modelo de la última respuesta: reaccioná a esa, dentro de la hora. Si la web te ofrece escribir un motivo, es opcional: solo se cuenta el pulgar.
- `/feedback TEXTO`: para contar con palabras qué anduvo bien o mal. Lo lee el administrador para mejorar el asistente.
- `/feedback private TEXTO`: queda solo en tu espacio; el administrador no lo lee ni lo recibe.

## 8. Cuando duerme

Si no lo usás durante unos 10 minutos, Hermes se duerme para ahorrar recursos de la máquina.

El primer mensaje después de dormir lo despierta y tarda unos segundos, a veces hasta medio minuto. Es normal.

Con `/sleep` lo dormís vos, de verdad. Los comandos corren al instante aunque Hermes esté contestando: no esperan a que termine. Si dejaste prendida una ubicación en vivo de Telegram, no hace nada mientras duerme: conviene apagarla.

## 9. Límites

- Una revisión de archivos que no encuentra nada **no prueba que esté a salvo**: solo que no figura como amenaza conocida.
- Hermes tiene que decirte cuando no revisó algo. Si no lo dice, preguntale.
- Puede equivocarse. Verificá los datos importantes: plata, salud, temas legales.
- Corta una respuesta con `/stop`; las descargas, con `/jobs stop`.

Este manual: /manual, o pedile a Hermes «mandame el manual en PDF».
