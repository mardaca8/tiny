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

# Runs in the page: expand "See more", then return the visible posts of the group feed.
EXTRACT_JS = r"""
async () => {
  const feed = document.querySelector('[role="feed"]');
  if (!feed) return null;
  const more = /^(See more|Žiūrėti daugiau|Rodyti daugiau|Ещё|Показать больше)$/i;
  for (const b of feed.querySelectorAll('div[role="button"]')) {
    if (more.test(b.innerText.trim())) { try { b.click(); } catch (e) {} }
  }
  await new Promise(r => setTimeout(r, 800));
  const posts = [];
  for (const item of feed.children) {
    // The post body; Facebook has used both attributes over the years.
    const body = item.querySelector('[data-ad-preview="message"], [data-ad-comet-preview="message"]');
    let text = body ? body.innerText : '';
    if (!text) {
      // Fallback: the longest block of auto-direction text that is not a comment.
      const blocks = [...item.querySelectorAll('div[dir="auto"]')]
        .filter(d => !d.closest('[role="article"] [role="article"]'))
        .map(d => d.innerText.trim());
      text = blocks.sort((a, b) => b.length - a.length)[0] || '';
    }
    let url = '';
    for (const a of item.querySelectorAll('a[href]')) {
      const h = a.href;
      if (/\/(posts|permalink)\/\d+|multi_permalinks=\d+|story_fbid=\d+/.test(h)) { url = h; break; }
    }
    if (text.trim()) posts.push({text: text.trim(), url});
  }
  return posts;
}
"""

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
    if page.url.split("?")[0].rstrip("/") == url.split("?")[0].rstrip("/"):
        page.reload(wait_until="domcontentloaded")
    else:
        page.goto(url, wait_until="domcontentloaded")
    try:
        page.wait_for_selector('[role="feed"]', timeout=30000)
    except PlaywrightError:
        raise FeedMissing()
    page.wait_for_timeout(2500)
    # On the very first run the posts already in the group are old news: remember them, skip them.
    baseline = store.post_count() == 0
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
            if store.add_post(pid, clean_url(post["url"]), post["text"], processed=baseline):
                new += 1
            else:
                known += 1
        if known >= 3:
            break  # reached posts stored last time: nothing new further down
        page.mouse.wheel(0, 2500)
        page.wait_for_timeout(1500)
    if os.environ.get("REIDAI_DUMP"):
        save_debug(page)  # to see what the page looked like when the posts were read
    return 0 if baseline else new


def save_debug(page):
    try:
        page.screenshot(path=os.path.join(DEBUG_DIR, "debug.png"))
        with open(os.path.join(DEBUG_DIR, "debug.html"), "w", encoding="utf-8") as f:
            f.write(page.content())
    except (PlaywrightError, OSError):
        pass
