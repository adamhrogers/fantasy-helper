/* M4's finish line: how many mornings in a row, ending with the newest finished one, were good
   (docs/m4-plan.md)? Good: the daily push went out before 8:00 a.m. Eastern, every league that got
   reports lately has one, no league's calls were held (ADR 0057), and Claude's words are in every
   report it had something to write about. What each call and attempt must carry (its registry row,
   its trace, its cost) can't be left out of the tables, so it isn't counted here. */
with clock as (select now() at time zone 'America/New_York' as eastern),
span as (
  select eastern::date - 29 as first_day,
         case when eastern::time >= '08:00' then eastern::date else eastern::date - 1 end as last_day
  from clock
),
daily as (
  select r.*,
    exists (
      select 1 from jsonb_array_elements(r.cards) c where c ->> 'id' = 'calls-held'
    ) as held,
    /* By the newest saved facts. None saved means they broke, and Claude's words went with them. */
    coalesce((
      select jsonb_array_length(coalesce(s.sheet -> 'moves', '[]')) > 0
          or jsonb_array_length(coalesce(s.sheet -> 'lock_choices', '[]')) > 0
          or coalesce(jsonb_typeof(s.sheet -> 'recap') = 'object', false)
      from fact_sheets s
      where s.league_id = r.league_id and s.kind = 'daily'
        and s.sheet ->> 'for_date' = r.for_date::text
      order by s.as_of desc, s.created_at desc limit 1
    ), true) as claude_due
  from reports r, span
  where r.kind = 'daily' and r.for_date between span.first_day - 7 and span.last_day
),
days as (
  select d::date as day
  from span, generate_series(
    greatest(span.first_day, (select min(for_date) from daily)), span.last_day, interval '1 day'
  ) d
),
results as (
  select days.day,
    case
      when count(r.id) = 0 then 'no report'
      when min(r.notified_at) is null then 'no push'
      when min(r.notified_at) at time zone 'America/New_York' >= days.day + time '08:00' then 'late'
      /* A report a rerun saved after the push was never announced. */
      when count(r.notified_at) < count(r.id) then 'a league was late'
      when count(r.id) < (
        select count(distinct e.league_id) from daily e
        where e.for_date between days.day - 7 and days.day - 1
      ) then 'a league has no report'
      when bool_or(r.held) then 'calls held'
      when bool_or(r.claude_due and r.engine_only) then 'without Claude'
      else 'good'
    end as result
  from days
  left join daily r on r.for_date = days.day
  group by days.day
),
last_miss as (select max(day) as day from results where result <> 'good')
select
  (select count(*) from results, last_miss
   where last_miss.day is null or results.day > last_miss.day) as good_in_a_row,
  5 as needed,
  (select day || ' ' || result from results
   where day = (select day from last_miss)) as last_miss
