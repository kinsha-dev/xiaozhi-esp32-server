# Task: X most-bookmarked top 10

Produce a ranked list of the 10 most-bookmarked X posts from the last 24 hours and save it here as `YYYY-MM-DD.md`.

## Steps

1. Search with the Exa connector (or any web search) for today's sources that print bookmark counts:
   - `aitimeline.news` X AI Daily and X English Topics Brief
   - `news.fyniks.co/pulse/`
   - searches for "bookmarks" / "收藏" plus today's date
2. Keep posts from the last 24 hours. Mark a post "time unconfirmed" if no post time is shown.
3. Rank by bookmark count. Columns: rank, author handle, one-line summary, bookmarks, post time, source.
4. Say what the list does not cover. Never invent a count or a link.

## Limits

- Read-only: no posting, liking, bookmarking or following.
- No new sign-ins, payments or bot-check bypassing.
- Counts a post claims about itself are not ranked.

## Known gaps

- No free source ranks all of X by bookmarks, so the result is a partial, source-limited ranking.
- A complete ranking needs a paid API (for example Xquik `/api/v1/x/tweets/top?metric=bookmarks&window=24h`, minimum $10 top-up). Not used.
