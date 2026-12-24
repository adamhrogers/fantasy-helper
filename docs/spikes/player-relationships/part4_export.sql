/* Part 4's input (README.md here): two lines per player and game since 2026-11-06, with the
   Sleeper projection and injury statuses as they stood at 8 a.m. Eastern that day ("morning")
   and at tip-off ("last"). Read-only. Public player data only: no league, roster or user. */
with games as (
  select id, espn_game_id, tip_utc from nba_games
  where season = 2027 and tip_utc >= '2026-11-06' and tip_utc < now()
), ids as (
  select player_id, min(external_id) as espn_id from player_external_ids
  where source = 'espn' and player_id in (select player_id from player_game_stats where played)
  group by player_id
), logs as (
  select p.player_id, p.game_id, p.game_date, p.team, p.played, g.espn_game_id, c.moment, c.cutoff
  from player_game_stats p join games g on g.id = p.game_id join ids on ids.player_id = p.player_id
  cross join lateral (values
    ('last', g.tip_utc),
    ('morning', (p.game_date + time '08:00') at time zone 'America/New_York')
  ) as c (moment, cutoff)
), projected as (
  select distinct on (l.player_id, l.game_id, l.moment)
    l.player_id, l.game_id, l.moment, s.pulled_at, r.games, r.minutes,
    r.pts, r.reb, r.ast, r.stl, r.blk, r.tov, r.fg3m, r.fgm, r.fga, r.ftm, r.fta
  from logs l
  join projection_rows r on r.player_id = l.player_id and r.game_date = l.game_date
  join projection_snapshots s on s.id = r.snapshot_id
  where s.provider = 'sleeper' and s.scope = 'week' and s.pulled_at < l.cutoff
  order by l.player_id, l.game_id, l.moment, s.pulled_at desc
), statuses as (
  select l.player_id, l.game_id, l.moment,
    (array_agg(i.status order by i.observed_at desc) filter (where i.provider = 'espn'))[1] as espn,
    (array_agg(i.status order by i.observed_at desc) filter (where i.provider = 'sleeper'))[1]
      as sleeper,
    (array_agg(i.status order by i.observed_at desc))[1] as latest
  from logs l
  join injury_observations i on i.player_id = l.player_id and i.observed_at < l.cutoff
  group by l.player_id, l.game_id, l.moment
)
select concat_ws(',', 'row', l.moment, ids.espn_id, l.espn_game_id, l.game_date, l.team,
  l.played::int, coalesce(st.espn, 'none'), coalesce(st.sleeper, 'none'),
  coalesce(st.latest, 'none'),
  coalesce(round(extract(epoch from l.cutoff - pr.pulled_at) / 3600, 1)::text, 'none'),
  coalesce(pr.games::text, 'none'), coalesce(pr.minutes::text, 'none'),
  coalesce(pr.pts, 0), coalesce(pr.reb, 0), coalesce(pr.ast, 0), coalesce(pr.stl, 0),
  coalesce(pr.blk, 0), coalesce(pr.tov, 0), coalesce(pr.fg3m, 0), coalesce(pr.fgm, 0),
  coalesce(pr.fga, 0), coalesce(pr.ftm, 0), coalesce(pr.fta, 0)) as line
from logs l
join ids on ids.player_id = l.player_id
left join projected pr on pr.player_id = l.player_id and pr.game_id = l.game_id
  and pr.moment = l.moment
left join statuses st on st.player_id = l.player_id and st.game_id = l.game_id
  and st.moment = l.moment
order by l.moment, l.game_date, l.espn_game_id, l.team, ids.espn_id
