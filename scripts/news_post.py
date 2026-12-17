#!/usr/bin/env python3
"""Twice-daily news + tech roundups for auto-post7: build ->
output/<niche>/YYYY-MM-DD-<slot>/ -> one scheduled Buffer post each.

Usage (two phases, because Buffer fetches the video by raw GitHub URL so
the commit must be pushed before scheduling):
    python scripts/news_post.py --build    [--niche news|tech] [--slot am|pm]
    python scripts/news_post.py --schedule [--niche news|tech] [--slot am|pm]
Slot defaults from the current UTC hour (<12 -> am), niche defaults to news.

Expects scripts/newsdesk.py and scripts/data/ne_110m_countries.geojson
(copied from tools/news-desk/ in the small-games repo; see SWAP.md).
"""
import datetime
import os
import re
import shutil
import sys
import zoneinfo

# ---- config: the only block you should need to touch ----
CONFIG = {
    # The two niches post to channels on SEPARATE Buffer accounts, so each
    # has its own token env var (never share one token across pipelines).
    # news = the channel swapped over from the dog-fight pipeline.
    "buffer_token_envs": {"news": "BUFFER_ACCESS_TOKEN_DOGS",
                          "tech": "BUFFER_ACCESS_TOKEN_TECH"},
    # Buffer channel name/displayName per niche. Leave "" and the schedule
    # step fails listing that account's channels to pick from.
    "buffer_channels": {"news": "ai_clean",  # owner-confirmed 2026-12-07
                        "tech": "spongebob_prime_"},  # owner-confirmed 2026-12-09
    # minutes between scheduling and the Buffer slot for the am run. Owner
    # chose "post immediately": 10 min is clock-skew safety, NOT review.
    "post_delay_minutes": 10,
    # the pm run posts at this local hour (9pm UK), DST-correct
    "evening_tz": "Europe/London",
    "evening_hour": 21,
    # output/<niche>/ folders older than this are deleted (keeps repo small)
    "keep_days": 7,
}
# ---------------------------------------------------------

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT_DIR = os.path.join(ROOT, "output")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import newsdesk  # noqa: E402


def slot_now(now_utc):
    return "am" if now_utc.hour < 12 else "pm"


def due_time(slot, now_utc):
    """am: now+delay (owner chose post-immediately). pm: today 21:00
    Europe/London as UTC; if the build somehow finished past that, fall
    back to now+delay rather than scheduling in the past."""
    fallback = now_utc + datetime.timedelta(minutes=CONFIG["post_delay_minutes"])
    if slot == "pm":
        local = now_utc.astimezone(zoneinfo.ZoneInfo(CONFIG["evening_tz"]))
        target = local.replace(hour=CONFIG["evening_hour"], minute=0,
                               second=0, microsecond=0)
        target = target.astimezone(datetime.timezone.utc)
        if target >= fallback:
            return target
    return fallback


def dst(niche, slot):
    # one folder (and so one video URL) per run: GitHub starts crons hours
    # late, so two runs could share a date+slot, overwrite one file and
    # Buffer re-posted the same video
    today = datetime.date.today().isoformat()
    run = os.environ.get("GITHUB_RUN_ID", "local")
    return os.path.join(OUT_DIR, niche, f"{today}-{slot}-{run}")


def posted_links(niche_dir):
    """Source URLs of every roundup still kept in output/<niche>/."""
    links = set()
    for n in os.listdir(niche_dir) if os.path.isdir(niche_dir) else []:
        md = os.path.join(niche_dir, n, "roundup.md")
        if os.path.isfile(md):
            with open(md, encoding="utf-8") as f:
                text = f.read()
            links |= set(re.findall(r"https?://\S+",
                                    text.partition("## Source URLs")[2]))
    return links


def build(niche, slot):
    newsdesk.set_niche(niche)
    newsdesk.POSTED_LINKS = posted_links(os.path.join(OUT_DIR, niche))
    newsdesk.main()  # fails loud if ElevenLabs is unavailable (Linux)
    pack = os.path.join(os.path.dirname(os.path.abspath(newsdesk.__file__)),
                        "packs",
                        datetime.date.today().isoformat()
                        + newsdesk.PACK_SUFFIX)
    d = dst(niche, slot)
    os.makedirs(d, exist_ok=True)
    for name in ("roundup.mp4", "roundup.md"):
        shutil.copy2(os.path.join(pack, name), os.path.join(d, name))
    niche_dir = os.path.join(OUT_DIR, niche)
    for n in newsdesk.stale_dirs(os.listdir(niche_dir), datetime.date.today(),
                                 keep_days=CONFIG["keep_days"]):
        shutil.rmtree(os.path.join(niche_dir, n))
        print(f"pruned output/{niche}/{n}")
    print(f"roundup copied to output/{niche}/{os.path.basename(d)}/")


def caption(niche, slot):
    with open(os.path.join(dst(niche, slot), "roundup.md"),
              encoding="utf-8") as f:
        md = f.read()
    m = re.search(r"## Caption\n\n(.+?)\n\n(#\S[^\n]*)", md, re.S)
    if not m:
        sys.exit("no caption found in roundup.md")
    return m.group(1).strip() + "\n\n" + m.group(2).strip()


def schedule(niche, slot):
    import buffer_client  # auto-post7's own scripts/buffer_client.py
    channel = CONFIG["buffer_channels"][niche]
    token_env = CONFIG["buffer_token_envs"][niche]
    if not channel:
        chans = buffer_client.list_channels(token_env)
        names = sorted({c.get("name") or c.get("displayName")
                        for c in chans if c})
        sys.exit(f"CONFIG['buffer_channels']['{niche}'] is empty - set it in "
                 f"scripts/news_post.py. Channels on this account: {names}")
    repo = os.environ.get("GITHUB_REPOSITORY", "workoutnow768-eng/auto-post7")
    branch = os.environ.get("GITHUB_REF_NAME", "main")
    video_url = (f"https://raw.githubusercontent.com/{repo}/{branch}/"
                 f"output/{niche}/{os.path.basename(dst(niche, slot))}/roundup.mp4")
    due = due_time(slot, datetime.datetime.now(datetime.timezone.utc))
    post = buffer_client.create_video_post(
        channel, caption(niche, slot), video_url,
        due.strftime("%Y-%m-%dT%H:%M:%SZ"), token_env)
    print(f"Buffer post queued for {due:%Y-%m-%d %H:%M} UTC ({niche}/{slot}): "
          f"id={(post or {}).get('id')}")


def _arg(name, default):
    return sys.argv[sys.argv.index(name) + 1] if name in sys.argv else default


if __name__ == "__main__":
    niche = _arg("--niche", "news")
    slot = _arg("--slot",
                slot_now(datetime.datetime.now(datetime.timezone.utc)))
    if niche not in CONFIG["buffer_channels"] or slot not in ("am", "pm"):
        sys.exit(f"bad --niche/--slot: {niche}/{slot}")
    if "--build" in sys.argv:
        build(niche, slot)
    elif "--schedule" in sys.argv:
        schedule(niche, slot)
    else:
        sys.exit("usage: news_post.py --build|--schedule "
                 "[--niche news|tech] [--slot am|pm]")
