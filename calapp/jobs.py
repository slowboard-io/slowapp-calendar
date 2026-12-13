"""The jobs (the entrypoint, __main__.py, runs them: `python3 -m calapp job <name>`).

  sync       kind sync, every 15 min: fetch every connected account, tag new series (AI once a
             day, from the cache otherwise), write the `agenda` artifact. A doc's on_change runs it
             too; then it rebuilds from the last fetch without the network or the AI. Both write
             the `upcoming` doc (the page's list of series and their tags) when it changed.
  calendars  kind sync, run by the UI: every account's calendars for the picker (result.json).
  render     no network, no secrets: the `agenda` slot feed, and the `full` screen of a Slowboard
             470 (540x960, g16), from the artifact.
"""
from datetime import timedelta

import slowapp_kit as kit
from slowapp_kit import Card, ContractError

from . import draw, full, platform, sync


@kit.job("sync")
def sync_job(ctx):
    if ctx.fixture:
        raise ContractError("sync fetches calendars: fixtures render from a saved artifacts/agenda/ instead")
    state = sync.State(ctx.data)
    # A doc's change rebuilds from the last fetch, if this /data has one. Without one (a first run,
    # or a hub that ran this for another board's /data) the rebuild would be an empty agenda, and
    # the wall would show "Nothing coming up" until the next sync: fetch instead.
    refetch = not platform.doc_change(ctx) or not state.state.get("last")
    req = platform.request(ctx)
    srcs = platform.account_sources(ctx, req) if refetch else []
    res = sync.run(ctx.now, srcs, platform.docs(ctx), state, tagger=platform.tagger(ctx, req) if refetch else None,
                   ai_hour=int(ctx.settings.get("ai_hour", 5)), force_ai=platform.force_ai(ctx), refetch=refetch)
    platform.write_agenda(ctx, res.rows)
    platform.write_upcoming(ctx, res.upcoming, ctx.now)
    state.save()
    kit.log("calendar: " + "; ".join(res.lines))
    ctx.write_summary("ok" if res.ok else "warn", res.lines,
                      [{"label": "Sync now", "job": "sync"}])


@kit.job("calendars")
def calendars_job(ctx):
    req = platform.request(ctx)
    ctx.result({"accounts": sync.calendars(platform.account_sources(ctx, req), platform.docs(ctx).shown)})


@kit.job("render")
def render(ctx):
    agenda = platform.read_agenda(ctx)
    t = ctx.for_
    until = max(draw.next_change(agenda, t), t + timedelta(minutes=5))
    for name, drawer in (("agenda", draw.cards), ("full", full.cards)):
        surface = ctx.feed(name)
        if surface is not None:
            ctx.write_feed(name, [Card(cid, img, title, peek=peek) for cid, img, title, peek in drawer(surface, agenda, t)],
                           valid_from=t, valid_until=until)

