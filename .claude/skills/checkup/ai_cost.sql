/* What Claude has cost on the scheduled reports this month (Eastern), its own adds included, and on the chat, which has
   its own limits (ADR 0071). The Claude Console also counts previews and checks made on a laptop. */
with clock as (select (now() at time zone 'America/New_York')::date as today),
spent as (
  select coalesce(sum(cost_usd), 0) as total,
         count(distinct (app_run_id, league_id)) as reports
  from brain_attempts, clock
  where purpose in ('report', 'pick')
    and (created_at at time zone 'America/New_York') >= date_trunc('month', today)
)
select
  round(total, 2) as usd_this_month,
  (select round(coalesce(sum(cost_usd), 0), 2) from brain_attempts
    where purpose = 'chat' and report_date >= date_trunc('month', today)) as chat_usd_this_month,
  reports,
  round(total / nullif(reports, 0), 3) as usd_per_report,
  round(total / extract(day from today)
          * extract(day from date_trunc('month', today) + interval '1 month - 1 day'), 2)
    as usd_month_at_this_pace
from spent, clock
