"""Watch a Facebook group in a real Chromium window and hand new posts to the database.

The browser keeps its profile (and so the Facebook login) in PROFILE_DIR. It runs on the
container's virtual screen, which you can open with noVNC to log in once by hand.
"""

import hashlib
import os
import random
import re
import time

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import sync_playwright

import store

PROFILE_DIR = os.environ.get("REIDAI_PROFILE") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "profile")
DEBUG_DIR = os.environ.get("REIDAI_DEBUG_DIR") or os.path.dirname(PROFILE_DIR)

# Runs in the page: expand "See more", then return the visible posts of the group feed:
# [{text, url, time, ago}], time being the post's full date as Facebook shows it on hover, and ago
# the short "20 ч." / "4 hours ago" next to the author's name.
EXTRACT_JS = r"""
async () => {
  const feed = document.querySelector('[role="feed"]');
  if (!feed) return null;
  const more = /^(See more|Žiūrėti daugiau|Rodyti daugiau|Daugiau|Ещё|Показать больше)$/i;
  for (const b of feed.querySelectorAll('div[role="button"]')) {
    if (more.test(b.innerText.trim())) { try { b.click(); } catch (e) {} }
  }
  await new Promise(r => setTimeout(r, 800));
  // Buttons and links under the post that are not its text.
  const ui = /^(See more|See less|See translation|Rate this translation|View more comments|View \d+ repl(y|ies)|Žiūrėti daugiau|Rodyti mažiau|Žiūrėti vertimą|Rodyti vertimą|Ещё|Показать меньше|Показать перевод|Оценить перевод|Смотреть другие комментарии|Посмотреть \d+ ответ\S*|Модератор выключил комментарии.*|Administratorius išjungė komentavimą.*|.*turned off commenting for this post\.?)$/i;
  const posts = [];
  for (const item of feed.children) {
    const article = item.querySelector('[role="article"]');
    if (!article) continue;
    const lines = [];
    for (const el of article.querySelectorAll('[dir="auto"]')) {
      if (el.querySelector('[dir="auto"]')) continue;  // only the innermost blocks
      if (el.closest('[role="article"]') !== article) continue;  // a comment
      if (el.closest('a, h2, h3, h4, [role="button"], form, [contenteditable]')) continue;  // author, buttons, comment box
      const t = el.innerText.trim();
      if (t && !ui.test(t)) lines.push(t);
    }
    let url = '', time = '', ago = '';
    for (const a of article.querySelectorAll('a[href]')) {
      if (a.closest('[role="article"]') !== article) continue;
      if (!/\/(posts|permalink)\/\d+|multi_permalinks=\d+|story_fbid=\d+/.test(a.href) || /comment_id=/.test(a.href)) continue;
      url = a.href;
      ago = a.innerText.trim();  // "20 ч.", "4 hours ago", "2h"
      const tip = document.getElementById(a.getAttribute('aria-describedby') || '');
      if (tip) time = tip.innerText.trim();
      break;
    }
    const text = lines.join('\n').replace(/\s*(…|\.\.\.)?\s*(Ещё|See more|Žiūrėti daugiau)$/i, '');
    if (text && url) posts.push({text, url, time, ago});
  }
  return posts;
}
"""

# Month names in the date Facebook shows, by the start of the word (Russian, Lithuanian, English).
MONTHS = [
    ("январ", "saus", "jan"), ("феврал", "vasar", "feb"), ("март", "kov", "mar"), ("апрел", "baland", "apr"),
    ("май", "мая", "geguž", "may"), ("июн", "biržel", "jun"), ("июл", "liep", "jul"), ("август", "rugpj", "aug"),
    ("сентябр", "rugsėj", "sep"), ("октябр", "spal", "oct"), ("ноябр", "lapkr", "nov"), ("декабр", "gruod", "dec"),
]


def parse_time(text):
    """Unix time of "Воскресенье, 13 декабрь 2026 г. в 22:02" / "Sunday, December 13, 2026 at 10:02 PM" /
    "2026 m. gruodžio 13 d. 22:02" (Vilnius time), or None."""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    low = text.lower()
    year = re.search(r"\b(20\d\d)\b", low)
    clock = re.search(r"(\d{1,2}):(\d{2})\s*([ap]\.?m\.?)?", low)
    words = re.findall(r"[^\W\d_]+", low)
    month = next((i + 1 for w in words for i, names in enumerate(MONTHS) if w.startswith(names)), None)
    rest = re.sub(r"\b20\d\d\b|\d{1,2}:\d{2}", " ", low)
    day = re.search(r"\b(\d{1,2})\b", rest)
    if not (year and clock and month and day):
        return None
    hour, minute = int(clock.group(1)), int(clock.group(2))
    if clock.group(3):
        hour = hour % 12 + (12 if clock.group(3).startswith("p") else 0)
    try:
        when = datetime(int(year.group(1)), month, int(day.group(1)), hour, minute, tzinfo=ZoneInfo("Europe/Vilnius"))
    except ValueError:
        return None
    return when.timestamp()


# Unit words of the short "how long ago" label (Russian, English, Lithuanian): seconds per unit.
AGO_UNITS = {}
for _words, _unit in [("мин m min mins minute minutes", 60),
                      ("ч час часа часов h hr hrs hour hours val", 3600),
                      ("д дн дня дней день d day days", 86400),
                      ("нед w wk week weeks sav", 7 * 86400)]:
    AGO_UNITS.update(dict.fromkeys(_words.split(), _unit))


def parse_ago(text):
    """(seconds, unit) for "20 ч." / "4 hours ago" / "2h" / "5 min."; (0, 60) for "just now"; else None."""
    low = text.lower()
    if re.search(r"только что|just now|ką tik|dabar", low):
        return 0, 60
    m = re.fullmatch(r"\s*(\d{1,3})\s*([^\W\d_]+)\.?(\s+(ago|назад|atgal))?\s*", low)
    if not m:
        return None
    unit = AGO_UNITS.get(m.group(2))
    return (int(m.group(1)) * unit, unit) if unit else None


def post_time(post, now=None):
    """When the post was made. The full date on hover is exact but sometimes comes in another time
    zone (10 hours behind on fresh posts); the short label is right but rounded down to its unit.
    So the full date is used only when it agrees with the label."""
    now = now or time.time()
    exact = parse_time(post.get("time") or "")
    ago = parse_ago(post.get("ago") or "")
    if ago is None:
        return exact
    seconds, unit = ago
    if exact is not None and now - seconds - unit - 120 <= exact <= now - seconds + 120:
        return exact
    return now - seconds


POST_ID_RE = re.compile(r"/(?:posts|permalink)/(\d+)|multi_permalinks=(\d+)|story_fbid=(\d+)")


def post_id(post):
    m = POST_ID_RE.search(post["url"] or "")
    if m:
        return next(g for g in m.groups() if g)
    # No link found: the text itself identifies the post.
    return "t" + hashlib.sha1(re.sub(r"\s+", " ", post["text"]).encode()).hexdigest()[:16]


def clean_url(url):
    m = POST_ID_RE.search(url or "")
    if not m:
        return ""
    group = re.search(r"/groups/([^/?#]+)", url)
    pid = next(g for g in m.groups() if g)
    return f"https://www.facebook.com/groups/{group.group(1)}/posts/{pid}/" if group else url.split("?")[0]


def logged_in(context):
    return any(c["name"] == "c_user" for c in context.cookies("https://www.facebook.com"))


def watch(group_url, every_s, notify, stop):
    """Poll the group until stop() is true. notify(text) reports problems once each."""
    url = group_url + ("&" if "?" in group_url else "?") + "sorting_setting=CHRONOLOGICAL"
    warned = set()

    def warn(key, text):
        print(f"warning: {text}", flush=True)
        if key not in warned:
            warned.add(key)
            notify(text)

    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(
            PROFILE_DIR,
            headless=False,  # on the virtual screen; headless Chromium is easier for Facebook to spot
            locale="lt-LT",
            timezone_id="Europe/Vilnius",
            viewport={"width": 1280, "height": 900},
            args=["--disable-blink-features=AutomationControlled", "--no-first-run", "--disable-features=Translate"],
        )
        page = context.pages[0] if context.pages else context.new_page()
        if not logged_in(context):
            page.goto("https://www.facebook.com/login", wait_until="domcontentloaded")
        while not stop():
            if not logged_in(context):
                # Leave the window alone, so a login typed through noVNC is not interrupted.
                warn("login", "Facebook: neprisijungta. Prisijunk per noVNC (http://<optiplex>:6080).")
                time.sleep(30)
                continue
            warned.discard("login")
            try:
                new = poll(page, url)
                warned.discard("feed")
                if new:
                    print(f"{new} new post(s)", flush=True)
            except PlaywrightError as e:
                print(f"warning: page failed ({e})", flush=True)
            except FeedMissing:
                save_debug(page)
                warn("feed", "Facebook: nerandu grupės įrašų (gal patikrinimas ar pasikeitė puslapis). "
                     f"Žr. noVNC ir {DEBUG_DIR}/debug.png")
            # Not on an exact beat, like a person checking now and then.
            time.sleep(every_s * random.uniform(0.75, 1.25))
        context.close()


class FeedMissing(Exception):
    pass


def poll(page, url):
    """Reload the group and store unseen posts. Returns how many were new."""
    group = "/groups/" + re.search(r"/groups/([^/?#]+)", url).group(1) + "/"
    if page.url.split("?")[0].rstrip("/") == url.split("?")[0].rstrip("/"):
        page.reload(wait_until="domcontentloaded")
    else:
        page.goto(url, wait_until="domcontentloaded")
    try:
        page.wait_for_selector('[role="feed"]', timeout=30000)
    except PlaywrightError:
        raise FeedMissing()
    page.wait_for_timeout(2500)
    seen, new = set(), 0
    # A few screens down catches everything posted since the last poll.
    for _ in range(4):
        posts = page.evaluate(EXTRACT_JS) or []
        known = 0
        for post in posts:
            pid = post_id(post)
            if pid in seen:
                continue
            seen.add(pid)
            if group not in post["url"]:
                continue  # a suggested post from another group
            if store.add_post(pid, clean_url(post["url"]), post["text"], post_time(post)):
                new += 1
            else:
                known += 1
        if known >= 3:
            break  # reached posts stored last time: nothing new further down
        page.mouse.wheel(0, 2500)
        page.wait_for_timeout(1500)
    if os.environ.get("REIDAI_DUMP"):
        save_debug(page)  # to see what the page looked like when the posts were read
    return new


def save_debug(page):
    try:
        page.screenshot(path=os.path.join(DEBUG_DIR, "debug.png"))
        with open(os.path.join(DEBUG_DIR, "debug.html"), "w", encoding="utf-8") as f:
            f.write(page.content())
    except (PlaywrightError, OSError):
        pass
