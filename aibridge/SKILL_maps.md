---
name: maps
description: "Places, routes and map pictures with checked coordinates: `gateway map search|near|points|route|where`. Use it for any where-is, how-do-I-get-there or mark-it-on-a-map request instead of web search coordinates or a hand-made HTML map."
version: 1.1.0
author: operator
license: MIT
platforms: [linux]
metadata:
  hermes:
    tags: [maps, geocoding, route, directions, transit, location]
---

# Maps

A model that takes coordinates from web search results and draws them on a Leaflet HTML page puts the pins in the wrong places, the page fails on a computer
(OpenStreetMap tiles: 403, CARTO: "API KEY REQUIRED"), and bus lines and frequencies it gives are guessed. One command does all of it right:

- `gateway map search "Reserva Ecológica Vicente López"`: up to 3 matches with address, coordinates, distance from
  the person's last pin, and a Google Maps link. Nearest to the person first; `--near PLACE` to look elsewhere.
- `gateway map near drinks` (or `supermarket`, `grocery`, `bar`, `cafe`, `pharmacy`, `atm`, `ice cream`...): the
  nearest places of a KIND around the person's last pin, from OpenStreetMap, with distance, mapped opening hours and a
  picture. Use it for "where can I buy / find X around here". `search` matches NAMES: a search such as "grocery kiosk
  beer" (in the local language) returns shops that carry those words in their name, far away, while closer shops that sell drinks are missed. Each line says whether the place is open now (open, closes 23:00 / closed, opens tomorrow 09:00), open ones come first and closed ones last: lead with what is open and mention a closed one only if nothing open is near. Mapped hours can be old: say "probably open", not "open".
- `gateway map points "Plaza X" "Street Y 1234, Palermo" "-34.6083,-58.3712"`: several places, numbered, on one picture.
- `gateway map route here "Parque Centenario" --mode transit`: the route. `--mode walk` (default), `car` or `bike`
  print distance, time and steps; `transit` prints the Google Maps link that routes buses, trains and the subte with
  real lines and times (no free service does that from here). Every route also draws the picture.
- `gateway map where` (or `map where "-34.60,-58.38"`): the street address, barrio and town of the person's last pin or
  of a point. Use it whenever you say where someone is.
- A PLACE is a text, `lat,lon`, a MAP LINK, or `here` for the person's last location pin (the track file).
- **A map link the person pastes** (`maps.app.goo.gl/...`, `google.com/maps/...`, OpenStreetMap, Apple Maps, Waze) is a place: pass the whole link
  as the PLACE, e.g. `gateway map where "https://maps.app.goo.gl/xyz"` for its address and how far it is from the person's last pin, or
  `gateway map route here "<link>"` to get there. The command reads where the link points (a short link is followed, nothing else is opened); never
  open it with the browser, never write coordinates from it yourself. If it says the place came from the NAME in the link, say so and ask if it is the right one.
- It works with or without a Geoapify key: without one (or when its daily quota ends) it searches with Photon and
  OpenStreetMap, routes with OpenStreetMap's router and draws the picture itself. Same commands, same output. Only
  when that keyless path could not answer does it print a 💡 line suggesting the person's own free key: pass that on
  once, in one sentence; never bring it up otherwise.

Rules:
- **Never write coordinates yourself**, not from memory and not from a web page. If `gateway map` does not find a place
  it says so: ask for the street, the barrio or the town and search again.
- **Never name a street, barrio or town from coordinates yourself**: a pin gets a barrio kilometres off. Run `gateway map where`.
- A name that came from a voice note may be misheard: a local shop's name can arrive as a similar-sounding word that only
  matches places in another country. When every match is far away the command says so: think of a nearby shop or place that
  sounds alike and search that, or ask.
- Never state bus numbers, train branches or frequencies that did not come from the link or a page you read in this
  turn; for public transport, send the link and say it opens the real route with the times of right now.
- Send the picture: the command prints a line `Map picture: PATH`; write `MEDIA:PATH` in your reply (the picture and the
  links open on any phone or computer). Put the "open the route" link in the same reply.
- Never build an HTML, Leaflet or Folium map, even when an interactive page is asked for: say the command draws a
  picture and gives a link per place (Google Maps opens them interactively), and send those.
- **Do not draw a map yourself with Folium, Leaflet, matplotlib, staticmap or tiles you fetch.** The model reaches for Folium again and again, and `folium` is not installed in `execute_code`; a hand-made page also has its pins off and its tiles refused (OpenStreetMap 403, CARTO "API KEY
  REQUIRED"). Any set of places is
  `gateway map points "A" "B" "C"` (numbered pins, one picture, a link per place), a route is `gateway map route`,
  what is around a point is `gateway map near KIND`. If the person wants something the command cannot do (colours per
  category, a layer, an interactive page), say what it cannot do and offer the picture plus links; do not improvise.
- Around a point that is not the person's pin: `gateway map near supermarket --near "-34.60,-58.38"` (the KIND comes
  first, the point goes in `--near`). A pair of coordinates written where the KIND goes is accepted as the point, but
  with no kind the command only explains this and searches nothing.

## Following a trip on a live location

The person shares a live location and asks where to get off or how long is left. A wrong answer here strands them: coordinates written from memory, an ETA worked out from them, a "wrong direction, get off" said to someone who is right, or a promised update that nothing will send.

- **Their track is the truth about where they are.** Read the last points of `/workdir/.location-track.jsonl` (each has the time of the update). If they say they are on the right bus, in the right direction or at a corner, believe it; never tell them to get off, or that they are going the wrong way, from your own coordinates or from a line description. If the track and what they say disagree, say both and ask.
- **Every stop or destination is looked up, never recalled:** `gateway map search "Street 1234, Town"` (or the crossing), and check that the match is where they said. Then `gateway map route` from their latest point for the distance; ETA from their speed on the track, as a range ("about 8 to 12 min"), and say how old their last point is when it is over 3 minutes.
- **Between their messages only a notice runs.** "Tell me when I am close" (in any language) is `gateway notice arrival "<stop, looked up>" --radius M` (skill `job-notify`: radius by speed, about 2 km on a bus, checked every 5 min); say "I will let you know" only with the id it printed. If it refuses (no live location, web chat), say so once and offer to answer on their next pin or a "where am I?".
- Do not list a line's branches, stops or frequencies from memory (see the rule above); the link opens the real thing.

## Venues and events nearby

The person reads on a phone while walking. List at most five, today's and what is open now first (`map near` marks open and closed), one short line each; leave out the kinds they said they do not want and other days unless asked. Put the link on the line: the venue's site, the ticket page (Passline...), the profile. Social accounts always as a full link (`https://instagram.com/name`), never a bare `@name`: in Telegram that is a Telegram username and opens nothing. Look first where it is open: the venue's website, the ticket site, a Telegram channel page (`https://t.me/s/name`). Instagram and Facebook show no posts without a login: say so in one sentence, ask for a screenshot of the post and read it with `vision_analyze`; no talk about terms of service.
