/* Every run since the start of yesterday (Eastern) that didn't simply succeed, then a count. */
with since as (
  select (date_trunc('day', now() at time zone 'America/New_York') - interval '1 day')
           at time zone 'America/New_York' as at
),
recent as (select runs.* from runs, since where started_at >= since.at)
select kind, status,
       to_char(started_at at time zone 'America/New_York', 'MM-DD HH24:MI') as started_eastern,
       errors::text as errors
from recent
where status <> 'succeeded'
union all
select 'all runs', count(*)::text, null, null from recent
order by started_eastern nulls last
