/* Claude's drafts for the newest 21 daily reports since the writer or the rules last changed.
   The same counting as evaluation/rewrites.py; tests/integration/test_checkup_queries.py holds
   the two together. */
with attempts as (
  select app_run_id, league_id, created_at, attempt_number, id, outcome,
         draft is not null as accepted,
         row(setup, model, effort, prompt_version, rules_version)::text as version
  from brain_attempts
  where purpose = 'report' and report_kind = 'daily'
),
reports as (
  select
    (array_agg(created_at order by created_at, attempt_number, id))[1] as created_at,
    (array_agg(attempt_number order by created_at, attempt_number, id))[1] as attempt_number,
    (array_agg(id order by created_at, attempt_number, id))[1] as id,
    (array_agg(version order by created_at, attempt_number, id))[1] as version,
    coalesce(
      not (array_agg(accepted order by created_at, attempt_number, id)
             filter (where outcome = 'ok'))[1],
      false) as rewritten,
    not bool_or(accepted) as fell_back
  from attempts
  group by app_run_id, league_id
),
newest_first as (
  select *, row_number() over w as n, first_value(version) over w as newest_version
  from reports
  window w as (order by created_at desc, attempt_number desc, id desc)
),
since_change as (
  select *,
         count(*) filter (where version <> newest_version) over (order by n) as changes
  from newest_first
)
select
  count(*) as reports,
  count(*) filter (where rewritten) as rewritten,
  count(*) filter (where fell_back) as fell_back
from since_change
where changes = 0 and n <= 21
