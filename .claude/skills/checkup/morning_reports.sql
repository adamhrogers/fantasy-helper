/* The last 30 Eastern days: did the daily report's push go out before 8:00 a.m.?
   notified_at is set once, when a push was accepted, and a rerun never resets it. */
with clock as (select now() at time zone 'America/New_York' as eastern),
span as (
  select
    greatest((select min(for_date) from reports where kind = 'daily' and notified_at is not null),
             eastern::date - 29) as first_day,
    case when eastern::time >= '08:00' then eastern::date else eastern::date - 1 end as last_day
  from clock
),
days as (
  select d::date as day
  from span, generate_series(span.first_day, span.last_day, interval '1 day') d
),
results as (
  select days.day,
    case
      when count(r.id) = 0 then 'no report'
      when min(r.notified_at) is null then 'no push'
      when min(r.notified_at) at time zone 'America/New_York' < days.day + time '08:00' then 'on time'
      else 'late'
    end as result
  from days
  left join reports r on r.kind = 'daily' and r.for_date = days.day
  group by days.day
)
select
  count(*) as days_checked,
  count(*) filter (where result <> 'on time') as days_missed,
  coalesce(string_agg(day || ' ' || result, ', ' order by day desc)
             filter (where result <> 'on time'), 'none') as missed
from results
