Idea

A Chromium browser runs in a container on the OptiPlex (next to reidai), with Facebook logged in, and
searches Facebook Marketplace, skelbiu.lt, vinted.lt, kaina24.lt and kainos.lt when asked in the topic
"Shmotki" of the Telegram group. It only answers questions; the one thing it watches is Lidl's leaflets.

How it works

- shmotki.py: Telegram bot (its own token), reads plain messages in TELEGRAM_THREAD_ID only and answers
  as a reply there: a status message that is edited into the answer. Bot texts are in Russian.
- query.py: the Gemini models of GEMINI_MODELS in order (GEMINI_API_KEY in .env; free tier: 500 requests a day
  each, a question takes two), then Ollama (the host's, shared with reidai) if none answers, turn the question
  into {query in Lithuanian, min/max price, shops, wish}, then picks the results that match the wish.
- shops.py: one persistent Chromium (async Playwright), a reused tab per shop, all shops at once.
  Cards are found generically: links matching the shop's item pattern, each grown to the largest block
  linking to no other item; the shop's parser reads title/price/extra from its lines. kainos.lt is read
  from its schema.org ItemList instead. Price ranges go into the search address and are checked again.
- With SURFSHARK_USER/SURFSHARK_PASS set, the whole browser (every shop, Facebook too) goes through
  Surfshark's Vilnius HTTPS proxy, the same server as benz (shops.PROXY_SERVER). Gemini, Ollama and Telegram do not.
- /elektronika (settings.yaml commands:) searches only anodas, rcl, lemona, evita. Their cards are found by a
  CSS selector ("css:..." in SHOPS) instead of an item link pattern; rcl.lt first shows product groups, so
  PREPARE opens its biggest subgroup. A shop with no results is searched again without the query's last word.
- /auto (settings.yaml commands:) searches car parts shops. trodo, ic24, autoaibe and daliubaze sit behind
  Cloudflare Turnstile (a checkbox in an iframe, also inside a normal page: TURNSTILE_JS), passed by hand.
- Every shop is searched for several spellings (query.variants: the model's query, the question itself when
  it has no Cyrillic, 5W-30/5W30, without a category word the model added, the model's own variants,
  without Lithuanian letters; settings query_variants), one after another in the shop's tab; results are
  merged in turns. Extra spellings wait 8 s for results instead of 20.
- Shops that often ask "are you human" (settings careful_shops, or a check in the last 14 days) are searched
  with only careful_variants strings: the kinds (query.KINDS) that found kept items there most often,
  learnt in /data/stats.json (stats.py). Items in the answer are sorted cheapest first.
- summary.py ends each answer with a conclusion worked out in code (not by the model): the lowest price,
  the best price per litre/kg/piece from sizes in the titles ("5L+1L", "4x500ml", "4L x 4vnt"), and the
  cheapest shop for each pack size sold by several shops. Out-of-stock items are marked and left out.
  Grams count only when written lowercase ("250g"): "5G" and "128 GB" are not weights.
- Model numbers in the question ("10a", "3b+", "5w30": letters with digits, not sizes like 128gb or 5l) must
  appear in a title (query.model_codes): "Pixel 9a" is dropped for "Pixel 10a" before the model filter.
  Cases, glass, bands, chargers and empty boxes (query.ACCESSORY_RE) are dropped too unless the question
  asks for one; what comes "with"/"su" the thing does not count.
- A question in Latin letters ("pixel watch") is mostly brands and names: each word (query.must_stems, accents
  ignored, endings of long words cut, short words whole) must be in every search string, else the question itself is searched (the model
  once made "pixel watch" into "rožikliai"), and in every title, when at least one title has them all.
- "Are you human" pages (Vinted, Cloudflare on kaina24) are not bypassed: the answer asks to pass them
  by hand in noVNC (port 6081; reidai has 6080, display :99 and VNC 5900, so shmotki uses :98 and 5901).
- debug-<shop>.png/html in /data show the page when a shop gave no results.
- lidl.py: with LIDL_THREAD_ID set, every lidl_every_hours the bot's browser (so the proxy) opens
  lidl.lt/c/kainu-leidiniai, takes the cards starting with a settings lidl_leaflets name ("NE MAISTO PREKIŲ
  PASIŪLYMAI"), reads each one's PDF and dates from endpoints.leaflets.schwarz/v4/flyer, and sends new ones
  to that topic as the PDF (uploaded, up to 50 MB; else a PDF link) with the leaflet's link. Sent identifiers
  are kept in /data/lidl.json; leaflets already over are skipped. `python lidl.py --dry` shows what is there.
