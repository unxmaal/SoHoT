# Watchdog Specification

## Purpose
A periodic process outside the jobs it watches: each wake it observes this machine, judges what it sees against a declared criteria table, acts from a fixed action set (or only says what it would do), and records every finding.

## Requirements

### Requirement: Periodic single wake
The watchdog SHALL run as a launchd agent on every machine role, waking on a calendar every few minutes, and SHALL let only one wake run at a time on a machine; requests it sends SHALL carry the purpose `watchdog`.

#### Scenario: Calendar schedule
- **WHEN** the launchd units are generated
- **THEN** the watchdog unit runs `serve-watchdog.sh` on minutes 0 to 55 in steps of 5, with no hour, no StartInterval and no RunAtLoad
Test: tests/test_launchd.py::test_the_watchdog_wakes_every_few_minutes_on_a_calendar

#### Scenario: A node keeps the watchdog
- **WHEN** the units are generated for the node role
- **THEN** the watchdog unit is present while the discover and audit units are not
Test: tests/test_launchd.py::test_a_node_keeps_the_watchdog_because_it_watches_this_machine

#### Scenario: A deploy does not kill a running wake
- **WHEN** an install runs while a watchdog wake is running
- **THEN** the watchdog unit is not booted out and the install reports it as deferred
Test: tests/test_launchd.py::test_install_does_not_kill_a_watchdog_wake_that_is_running

#### Scenario: A second wake while one holds the lock
- **WHEN** a wake starts while another wake holds the watchdog's lock file
- **THEN** it returns busy at once and records nothing
Test: tests/test_watchdog.py::test_a_second_wake_while_one_holds_the_lock_does_nothing

#### Scenario: Purpose tag
- **WHEN** the watchdog command runs
- **THEN** the process purpose is `watchdog`
Test: tests/test_purpose_825.py::test_the_watchdog_sends_watchdog

### Requirement: Dry run unless enabled
The watchdog SHALL act only when `LH_WATCHDOG_ACT` is exactly `1` or `--act` is given, and `--dry-run` SHALL override both; in a dry run it SHALL print and record what it would do (outcome `dry-run`) and take no action.

#### Scenario: The switch must be exactly 1
- **WHEN** the environment has no switch, or `LH_WATCHDOG_ACT=yes`
- **THEN** the watchdog is not acting
- **AND** with `LH_WATCHDOG_ACT=1` it is acting
Test: tests/test_watchdog.py::test_acting_needs_the_env_switch_or_the_flag

#### Scenario: A dry-run wake
- **WHEN** a dry-run wake finds an orphan
- **THEN** no hand is called, the row has action `reap`, `dry_run` 1 and outcome `dry-run`
- **AND** the log line starts `[dry-run] would reap`
Test: tests/test_watchdog.py::test_a_dry_run_records_what_it_would_do_and_does_nothing

#### Scenario: A dry-run notify shows nothing
- **WHEN** a dry-run wake judges a criterion whose action is notify
- **THEN** no desktop notification is posted and the row records notify with outcome `dry-run`
Test: tests/test_watchdog.py::test_a_dry_run_records_the_notify_and_shows_nothing

#### Scenario: The install keeps the switch
- **WHEN** the units are generated once with `LH_WATCHDOG_ACT=1` and again without it
- **THEN** the watchdog unit keeps `LH_WATCHDOG_ACT=1` and no other unit gets it
Test: tests/test_launchd.py::test_the_watchdog_acts_only_once_enabled_and_keeps_the_switch

#### Scenario: --dry-run beats the switch
- **WHEN** `LH_WATCHDOG_ACT=1` is set and `--dry-run` is given
- **THEN** the wake runs as a dry run
Test: untested

### Requirement: Positive identification
The watchdog SHALL judge only subjects it identified as SoHoT's own: the discover agent (the launchd discover pid whose command is the discover loop), a work queue job (a pid file naming its group leader), and an evals.run group owned by one of those, writing a progress file, or reparented to launchd; any other evals.run SHALL be listed as left alone and never judged.

#### Scenario: An eval under a queue job
- **WHEN** an evals.run group descends from a queue job's leader
- **THEN** the job is the only top-level subject and the eval is its child, owned by that job, with its own group
Test: tests/test_watchdog.py::test_an_eval_under_a_queue_job_is_that_job_s_child_and_not_a_top_level_subject

#### Scenario: An eval started in a terminal
- **WHEN** an evals.run runs under a shell with no queue job, discover agent or progress file
- **THEN** it is listed as unowned and no finding is made on it
Test: tests/test_watchdog.py::test_an_eval_a_person_started_in_a_terminal_is_left_alone

#### Scenario: The discover pid must run the discover loop
- **WHEN** launchd names a discover pid whose command is something else
- **THEN** no discover subject is made
Test: tests/test_watchdog.py::test_the_discover_agent_is_identified_by_launchd_pid_and_its_command

#### Scenario: Long command lines are read whole
- **WHEN** a process has a command line longer than the terminal width
- **THEN** the process listing keeps the tail of its argv
Test: tests/test_ps_width_1065.py::test_the_watchdog_listing_keeps_the_tail_of_a_long_argv_at_80_columns

#### Scenario: Elapsed times in every ps form
- **WHEN** ps prints elapsed time as mm:ss or dd-hh:mm:ss, or prints an unparsable line
- **THEN** each is read in seconds and the bad line is skipped
Test: tests/test_watchdog.py::test_ps_output_parses_elapsed_times_in_every_form

#### Scenario: The eval and loop patterns match the sweep guard's
- **WHEN** the watchdog and the sweep guard recognise an evals.run or a discover loop
- **THEN** they use the same eval pattern and both match the loop command
Test: tests/test_sweep_guard_1000.py::test_the_guard_reads_what_the_harness_writes

### Requirement: Signal only groups that are wholly SoHoT's
The watchdog SHALL signal a process group only when every live member is SoHoT's (an eval group of evals.run processes only, or a queue job's group), and stop and reap SHALL refuse a subject without such a group; before it signals a stop it SHALL write each of the subject's run directories a stop file naming the criterion, so the measure step can tell an overrun from any other stop (#1409).

#### Scenario: A mixed group
- **WHEN** an eval's process group also holds a non-eval process
- **THEN** the eval subject has no signalable group
Test: tests/test_watchdog.py::test_a_group_with_anything_but_evals_in_it_cannot_be_signalled

#### Scenario: Stop without a group
- **WHEN** stop is asked for a subject with no group of ours
- **THEN** the outcome starts `refused`
Test: tests/test_watchdog.py::test_stop_refuses_a_subject_with_no_group_of_ours

#### Scenario: Stop terminates the group
- **WHEN** stop is asked for a subject with a group
- **THEN** the group is sent TERM, then KILL after the stop grace, and the outcome names the group
Test: tests/test_watchdog.py::test_stop_terminates_a_fake_process_group

#### Scenario: A stop names its criterion first
- **WHEN** stop is asked for a subject with a group and a progress file
- **THEN** the run directory's stop file names the finding's criterion before the group is signalled
Test: tests/test_overrun_864.py::test_the_watchdog_names_its_criterion_in_the_run_directory_before_it_signals

#### Scenario: A refused stop names nothing
- **WHEN** stop is refused for want of a group
- **THEN** no stop file is written
Test: tests/test_overrun_864.py::test_a_stop_refused_for_want_of_a_group_names_no_reason

### Requirement: Missing inputs skip a criterion
The watchdog SHALL skip each criterion whose needed observation could not be made, recording why, and SHALL treat an observation that raises as a gap rather than a lost wake.

#### Scenario: No progress file
- **WHEN** no running eval has written a progress file
- **THEN** overrun and no_progress are skipped with a reason naming the progress file, and long_run is still judged
Test: tests/test_watchdog.py::test_criteria_that_need_a_progress_file_are_skipped_and_say_so_without_one

#### Scenario: Unreadable served models
- **WHEN** reading the served models raises
- **THEN** idle_unload is skipped with the error as its reason and the wake goes on
Test: tests/test_idle_unload_1157.py::test_an_unreadable_server_is_a_gap_not_a_lost_wake

#### Scenario: No mcp unit
- **WHEN** no mcp unit is loaded
- **THEN** stale_mcp is skipped and says no mcp unit is loaded
Test: tests/test_mcp_orphans_1155.py::test_with_no_mcp_unit_the_criterion_is_skipped_and_says_why

#### Scenario: Unreadable contention
- **WHEN** reading the hold or the served requests raises
- **THEN** contention is skipped with the error as its reason and the wake goes on
Test: tests/test_contention_1509.py::test_an_unreadable_contention_reading_skips_the_criterion_and_the_wake_goes_on

### Requirement: A fixed criteria table and action set
The watchdog SHALL judge only the criteria in its table, each mapping to a first action and a different escalation drawn from the fixed set note, notify, file, pause, stop, reap, unload, restart, with its thresholds in registered knobs; the mapping SHALL be long_run notify then pause, overrun file then stop, no_progress notify then stop, orphan reap then file, stale_mcp notify then file, contention pause then notify, idle_lock note then file, idle_model note then unload, idle_unload unload then notify, memory notify then pause, memory_warn notify then unload, gateway_down notify then restart, mlx_dead restart then notify, node_fallbacks notify then file.

#### Scenario: Table integrity
- **WHEN** the criteria table is loaded
- **THEN** ids are unique, every action and escalation is in the fixed set and differs, every named knob is registered, and every action in the set is used
Test: tests/test_watchdog.py::test_every_criterion_maps_to_actions_from_the_fixed_set_and_names_registered_knobs

#### Scenario: An action outside the set
- **WHEN** a hand is asked for an action not in the set
- **THEN** it raises and does nothing
Test: tests/test_watchdog.py::test_an_action_outside_the_fixed_set_is_refused

#### Scenario: One failed action does not end the wake
- **WHEN** an action raises
- **THEN** its outcome is recorded as `<action> failed: ...` and the remaining findings are still acted on
Test: untested

### Requirement: Escalation on repeat
The watchdog SHALL take a criterion's escalation instead of its first action when at least `ESCALATE_AFTER` earlier rows of the same criterion, subject, dry-run state and machine fall inside `ESCALATE_WINDOW_S`.

#### Scenario: The third trip escalates
- **WHEN** an orphan is found on three acting wakes inside the window
- **THEN** the first two reap and the third files, marked escalated
Test: tests/test_watchdog.py::test_acting_records_the_outcome_and_escalates_on_repeat

#### Scenario: Trips spread past the window
- **WHEN** the same trips are each more than the window apart
- **THEN** every one takes the first action
Test: tests/test_watchdog.py::test_trips_outside_the_window_do_not_escalate

#### Scenario: Dry-run trips do not count
- **WHEN** dry-run wakes tripped a criterion and then an acting wake trips it
- **THEN** the acting wake takes the first action
Test: tests/test_watchdog.py::test_dry_run_trips_never_escalate_a_real_action

### Requirement: Every finding is recorded
The watchdog SHALL insert one `watchdog_actions` row per finding with time, machine, criterion, subject, action, escalated, dry_run, outcome and evidence that adds how the subject was identified, pid, pgid, command, owner and a fingerprint stable across pids. Each row SHALL also carry what came of the act as a result code, whether it showed a notification, the subject's queue job id, process group and run directory, and every reader that decides SHALL select on those, never on the outcome sentence or the subject label (#1778).

#### Scenario: A reworded sentence changes no decision
- **WHEN** the notified and held sentences are reworded
- **THEN** a repeat notification is still held by the stored flag and counted as held
Test: tests/test_watchdog_record_1778.py::test_a_notification_is_held_by_the_notified_flag_whatever_its_sentence_says

#### Scenario: An overrun stop is found by its run directory
- **WHEN** an acted overrun stop is recorded for a run under any sentence
- **THEN** overrun_stopped is true for that run directory only
Test: tests/test_watchdog_record_1778.py::test_an_overrun_stop_is_found_by_its_run_dir_whatever_its_sentence_says

#### Scenario: A refused stop is no overrun
- **WHEN** the hands refuse an overrun stop for want of a process group
- **THEN** its row's result is refused and overrun_stopped is false
Test: tests/test_watchdog_record_1778.py::test_a_stop_the_hands_refused_is_no_overrun

#### Scenario: A paused job is found by its id
- **WHEN** the watchdog paused a queue job for contention under any subject label
- **THEN** contention and the paused-job cause find it by job id
Test: tests/test_watchdog_record_1778.py::test_contention_finds_the_paused_job_by_its_id_not_its_label

#### Scenario: Evidence carries identification
- **WHEN** a finding is recorded
- **THEN** its evidence holds `identified_by`, the pgid and a fingerprint
Test: tests/test_watchdog.py::test_a_dry_run_records_what_it_would_do_and_does_nothing

#### Scenario: Fingerprint stability
- **WHEN** the same criterion trips on the same kind of command with different pids
- **THEN** the fingerprints are equal, and a different criterion gives a different one
Test: tests/test_watchdog.py::test_the_fingerprint_survives_a_new_pid_and_changes_with_the_criterion

### Requirement: A time limit never stops a job
No length or contention limit (long_run, contention) SHALL stop a job; when the action a wake takes is pause and the subject has no progress file to pause through, the watchdog SHALL notify instead, recording why in the evidence, and the job SHALL run on.

#### Scenario: No stop in a time limit's row of the table
- **WHEN** the criteria table is loaded
- **THEN** neither long_run nor contention has stop as its action or escalation
Test: tests/test_watchdog_limits_1369.py::test_no_length_or_contention_limit_ever_stops_a_job

#### Scenario: A job with nothing to pause through
- **WHEN** contention trips on a job with no progress file on every wake past the escalation
- **THEN** every row is notify, the first ones say it is unpausable, and no pause or stop is asked for
Test: tests/test_watchdog_limits_1369.py::test_a_contended_job_with_no_progress_file_is_notified_about_on_every_trip_and_never_stopped

#### Scenario: A dry run says the same
- **WHEN** a dry-run wake judges contention on a job with no progress file
- **THEN** it says it would notify
Test: tests/test_watchdog_limits_1369.py::test_a_dry_run_says_it_would_notify_when_there_is_nothing_to_pause

### Requirement: long_run
The watchdog SHALL find long_run on each non-orphan top-level subject whose elapsed time exceeds its kind's limit at any hour, recording the kind and the limit as `<knob>>N`; the kind SHALL be sweep (the discover agent), confirm (`adopt --confirm`), adopt, eval (an evals.run) or other, read from the command, and each kind's limit SHALL be its own registered knob (`watchdog_long_run_<kind>`), 8 h by default. Its action SHALL be notify, escalating to pause.

#### Scenario: The limit
- **WHEN** a job has run just past its limit
- **THEN** long_run trips, and just under it does not
Test: tests/test_watchdog.py::test_long_run_trips_past_its_limit_and_not_before

#### Scenario: The same by day and at night
- **WHEN** a job just under and just past the limit is judged at noon and at night
- **THEN** it trips past the limit at both hours and under it at neither
Test: tests/test_watchdog.py::test_long_run_is_the_same_by_day_and_at_night

#### Scenario: The kind is read from the command
- **WHEN** a job runs `adopt --confirm`, `adopt`, an evals.run or another command
- **THEN** its kind is confirm, adopt, eval or other
Test: tests/test_watchdog_limits_1369.py::test_a_job_s_kind_is_read_from_its_command

#### Scenario: The sweep and an unowned eval
- **WHEN** the subject is the discover agent, or an eval no job owns
- **THEN** its kind is sweep, or eval
Test: tests/test_watchdog_limits_1369.py::test_the_discover_agent_is_a_sweep_and_an_unowned_eval_an_eval

#### Scenario: One registered knob per kind and limit
- **WHEN** each kind's limit is looked up
- **THEN** it is a registered knob in seconds with a limit name, evidence in its note, 8 h, and no day limit knob remains
Test: tests/test_watchdog_limits_1369.py::test_every_kind_has_a_registered_knob_defaulting_to_8_h_day_or_night

#### Scenario: Raising one kind's limit
- **WHEN** the adopt limit is raised and an adopt job and another job are past the old limit
- **THEN** only the other job trips, with its kind and `watchdog_long_run_other>N` in the evidence
Test: tests/test_watchdog_limits_1369.py::test_raising_one_kind_s_limit_lets_that_kind_run_on_while_another_still_trips

#### Scenario: Notify, then pause, never stop
- **WHEN** two jobs past the limit trip on three acting wakes, one with a progress file and one without
- **THEN** the first is notified twice then paused, escalated; the second is notified each time; nothing is stopped
Test: tests/test_watchdog_limits_1369.py::test_long_run_notifies_then_pauses_through_the_progress_file_and_never_stops

### Requirement: overrun
The watchdog SHALL find overrun on an eval with at least `OVERRUN_MIN_CASES` (3) cases done when a candidate's observed seconds per case exceed `OVERRUN_FACTOR` (2) times its plan; in a paired run a challenger SHALL instead be judged against the incumbent on at least `OVERRUN_MIN_PAIRS` (5) shared cases, per reply token when both have token counts and per second otherwise, against the plan's ratio, including incumbent cells taken from stored draws; a cell that is harness_error or carries no seconds SHALL NOT be paired, and a challenger left without enough measured pairs for that reason SHALL be judged per case against its own plan (#1654).

#### Scenario: Over and under the factor
- **WHEN** a single-candidate eval's observed rate is just over, or just under, the factor times its plan
- **THEN** overrun trips naming the candidate, or does not
Test: tests/test_watchdog.py::test_overrun_trips_at_the_factor_over_plan_and_not_under_it

#### Scenario: Too few cases
- **WHEN** fewer than the minimum cases are done
- **THEN** overrun does not trip however slow
Test: tests/test_watchdog.py::test_overrun_waits_for_enough_cases

#### Scenario: Slower per token on the same cases
- **WHEN** a challenger takes three times the seconds per reply token on paired cases
- **THEN** overrun trips with basis `seconds per reply token` and the pair count
Test: tests/test_overrun_864.py::test_a_challenger_three_times_slower_per_token_on_the_same_cases_is_an_overrun

#### Scenario: More tokens at the same speed
- **WHEN** a challenger writes three times the tokens at the same speed
- **THEN** overrun does not trip
Test: tests/test_overrun_864.py::test_a_challenger_that_writes_three_times_the_tokens_at_the_same_speed_is_not

#### Scenario: No token counts
- **WHEN** rows carry no token counts
- **THEN** paired seconds are compared, with basis `seconds`
Test: tests/test_overrun_864.py::test_without_token_counts_the_paired_seconds_are_compared

#### Scenario: Too few pairs
- **WHEN** fewer than the minimum cases are paired
- **THEN** the challenger is not judged
Test: tests/test_overrun_864.py::test_a_challenger_is_not_judged_before_enough_cases_are_paired

#### Scenario: The incumbent keeps its own plan
- **WHEN** the incumbent of a paired run is far over its own plan
- **THEN** overrun trips on the incumbent
Test: tests/test_overrun_864.py::test_the_incumbent_of_a_paired_run_is_still_judged_against_its_own_plan

#### Scenario: Reused incumbent cells
- **WHEN** a paired run reuses the incumbent's stored draws
- **THEN** the incumbent's stored times form the pairs
Test: tests/test_incumbent_reuse_1094.py::test_the_watchdog_judges_the_challenger_against_the_stored_incumbent_time

#### Scenario: Incumbent cells that measured nothing
- **WHEN** a challenger within its plan per case shares its cases only with incumbent cells that are harness_error or carry no seconds
- **THEN** overrun does not trip, and a cut says the challenger was judged per case
Test: tests/test_overrun_1654.py::test_a_challenger_within_plan_against_an_incumbent_that_measured_nothing_is_not_an_overrun

#### Scenario: Over plan per case with no measured incumbent
- **WHEN** that challenger is over the factor times its own plan per case
- **THEN** overrun trips with basis `seconds per case` and a why
Test: tests/test_overrun_1654.py::test_a_challenger_over_plan_per_case_is_still_an_overrun_when_the_incumbent_measured_nothing

### Requirement: no_progress
The watchdog SHALL find no_progress on an eval whose last finished case (or start) is older than the larger of `STALL_S` (1800 s) and `STALL_CASES` (10) planned cases.

#### Scenario: Stalled and moving
- **WHEN** no case finished for longer than the stall time
- **THEN** no_progress trips, and a run that finished a case a minute ago does not
Test: tests/test_watchdog.py::test_no_progress_trips_when_no_case_finished_for_the_stall_time

#### Scenario: A slow plan gets its planned cases
- **WHEN** ten planned cases take longer than the stall time
- **THEN** that longer limit applies
Test: tests/test_watchdog.py::test_no_progress_allows_a_slow_plan_its_planned_cases

### Requirement: orphan
The watchdog SHALL find orphan on a top-level subject at least `ORPHAN_GRACE_S` (120 s) old that is an unowned evals.run reparented to launchd or a queue job whose worker is not running or whose row is not running, and reap SHALL refuse a subject not marked orphan.

#### Scenario: A reparented eval
- **WHEN** an evals.run with parent 1 is past the grace, or inside it
- **THEN** orphan trips, or does not
Test: tests/test_watchdog.py::test_an_eval_reparented_to_launchd_is_an_orphan_once_past_the_grace

#### Scenario: A queue job with no worker or a settled row
- **WHEN** a job's group is alive with no worker running, or with its row cancelled
- **THEN** orphan trips, and with a running worker and row it does not
Test: tests/test_watchdog.py::test_a_queue_job_with_no_worker_or_a_settled_row_is_an_orphan

#### Scenario: Reap only an orphan
- **WHEN** reap is asked for a group not marked orphan, then for one marked orphan
- **THEN** the first is refused and left running, the second is terminated
Test: tests/test_watchdog.py::test_reap_kills_an_orphan_group_and_refuses_one_that_is_not

### Requirement: contention
At any hour, the watchdog SHALL find contention on the non-orphan top-level subject whose own process, one of its evals or any descendant holds the GPU lock, while the owner's gpu hold is in force or a client request the gateway answered (purpose work or unknown) ended inside the last `contention_idle` seconds and after the subject started, outside every span the subject's evals yielded to serving; when the lock's holder cannot be told it SHALL judge every such subject except one whose evals all hold a cloud slot, and it SHALL never judge a job a client waits on (requested through the MCP). Its action SHALL be pause, escalating to notify.

#### Scenario: Served since it started, by day or at night
- **WHEN** a job holding the GPU lock runs at noon and at night with a client served since it started, one served before it started, and none
- **THEN** contention trips the first time at both hours and not the other two
Test: tests/test_watchdog.py::test_contention_trips_on_a_client_served_since_the_job_started_by_day_or_night

#### Scenario: A client the eval already yielded to
- **WHEN** a client was served inside a span the job's eval yielded to serving, or while a yield is still in progress
- **THEN** contention does not trip for it
Test: tests/test_hold_scopes_1558.py::test_a_client_the_eval_already_yielded_to_does_not_pause_it

#### Scenario: A client outside any yield
- **WHEN** a client was served after the eval's only yield ended
- **THEN** contention trips with that request as its evidence
Test: tests/test_hold_scopes_1558.py::test_a_client_served_outside_any_yield_still_pauses_it

#### Scenario: Only the GPU lock's holder trips
- **WHEN** two jobs run while a client is served, one whose eval holds the GPU lock, and then the lock is free
- **THEN** only the holder trips, and with the lock free neither does
Test: tests/test_watchdog_limits_1369.py::test_contention_judges_only_the_job_whose_eval_holds_the_gpu_lock

#### Scenario: A descendant holds the lock
- **WHEN** a helper process in its own group under a job holds the GPU lock
- **THEN** that job trips contention
Test: tests/test_watchdog_limits_1369.py::test_a_lock_held_by_any_descendant_of_a_job_is_that_job_s

#### Scenario: A holder that is not ours
- **WHEN** a process no job or sweep owns holds the GPU lock
- **THEN** no job trips contention
Test: tests/test_watchdog_limits_1369.py::test_a_lock_held_by_something_not_ours_trips_no_job

#### Scenario: An unknown holder
- **WHEN** the GPU lock cannot be read, or is held with no pid in its record
- **THEN** every job trips, its evidence saying the holder cannot be told
Test: tests/test_watchdog_limits_1369.py::test_an_unknown_holder_judges_every_job_as_before

#### Scenario: A cloud-only job
- **WHEN** a job's eval holds a cloud slot and the job holds no GPU lock
- **THEN** contention does not trip, also when the holder cannot be told, and it does when the job holds the GPU lock
Test: tests/test_cloud_lock_1135.py::test_the_watchdog_does_not_pause_a_cloud_job_for_contention

#### Scenario: A job a client waits on
- **WHEN** an MCP image job holds the GPU lock under a hold and a served client, then the same job queued from the CLI
- **THEN** the MCP job does not trip, and the CLI job trips with the hold and the served count in its evidence
Test: tests/test_contention_1509.py::test_the_watchdog_never_pauses_a_job_a_client_waits_on

#### Scenario: A job with a progress file is paused, then notified about
- **WHEN** contention trips on a GPU job with a progress file on three acting wakes inside the window
- **THEN** the first two pause it and the third notifies, escalated
Test: tests/test_watchdog_limits_1369.py::test_a_contended_job_with_a_progress_file_is_paused_then_notified_about

#### Scenario: The cut it records
- **WHEN** contention judges a job with a client served before it started, under a hold, and with a client served since
- **THEN** only the last records a contention_idle cut
Test: tests/test_limit_cuts_1087_harness_tz.py::test_a_gpu_job_paused_for_a_served_client_is_a_contention_idle_cut

### Requirement: The day hours are the watchdog's own
`DAY_START_HOUR` and `DAY_END_HOUR` SHALL set only when an idle served model is given back sooner, never a GPU limit; the discover agent SHALL start at the hours `DISCOVER_HOURS` in scripts/launchd.sh installs, and the default discover hours SHALL fall outside the day hours.

#### Scenario: The default sweep starts at night
- **WHEN** the launchd script's default discover hours are read
- **THEN** none of them falls inside the watchdog's day hours
Test: tests/test_watchdog_limits_1369.py::test_the_default_discover_hours_fall_outside_the_watchdog_day

#### Scenario: Moving the day end moves no sweep
- **WHEN** the day end hour is changed
- **THEN** the discover hours are unchanged and the day end knob's note names DISCOVER_HOURS as the discover agent's start
Test: tests/test_watchdog_limits_1369.py::test_moving_the_day_end_does_not_move_the_discover_hours

### Requirement: The owner's hold
`soh gate hold "<who, why>" [--until WHEN]` SHALL keep GPU jobs and deploys from starting and make the watchdog pause a running batch GPU job, until `soh gate release` or its end; a hold without words or with an end already past MUST be refused, and `soh day` no longer exists.

#### Scenario: Hold, status and release
- **WHEN** a hold is asked without words, then given, shown, released, and given again to end in a minute
- **THEN** the first is refused, the gate is closed naming the hold, status shows it, release opens the gate, the timed hold closes it until its end, and `soh day clear` is not a command
Test: tests/test_contention_1509.py::test_an_owner_hold_closes_the_gate_until_released_or_its_end

### Requirement: idle_lock
The watchdog SHALL find idle_lock when the eval lock is held, no top-level subject is running, and the holder's `since` is at least `IDLE_HOLD_S` old or unknown.

#### Scenario: Old, fresh and busy
- **WHEN** the lock has been held past the limit with nothing running
- **THEN** idle_lock trips, and a fresh hold or a running job does not trip it
Test: tests/test_watchdog.py::test_idle_lock_trips_only_when_nothing_runs_and_it_is_old

#### Scenario: A holder with no start time
- **WHEN** the holder record has no `since` and nothing is running
- **THEN** idle_lock trips on the first wake
Test: untested

### Requirement: idle_model
With nothing running, the watchdog SHALL find idle_model on each router-resident model that no lane, adoption or alias protects, and its unload SHALL go through the router's own release and protection.

#### Scenario: Resident with nothing running
- **WHEN** an unprotected model is resident and nothing runs
- **THEN** idle_model trips, and not while a job runs or with nothing resident
Test: tests/test_watchdog.py::test_idle_model_trips_on_an_unprotected_resident_model_with_nothing_running

#### Scenario: Unload through the router
- **WHEN** unload is taken for idle_model
- **THEN** the router releases the stem, and when it keeps it the outcome starts `kept`
Test: tests/test_watchdog.py::test_unload_goes_through_the_router_s_own_protection

### Requirement: idle_unload
The watchdog SHALL find idle_unload on each loaded router model and each mlx model other than its boot model that has no request in flight and has been idle at least `IDLE_UNLOAD_DAY_S` inside the day hours or the router's own idle sleep (`SERVE_IDLE_UNLOAD_S`) outside them; idle time SHALL start at the latest of the residency first seen, the last wake a running eval named it (or an eval had no progress file, or a request was in flight), and its last request other than watchdog or smoke traffic; the unload SHALL give back lane and adopted models too.

#### Scenario: Day limit
- **WHEN** a loaded model's last request is exactly the day limit ago at noon
- **THEN** idle_unload trips with server, model, idle seconds, limit and day, and one second less does not
Test: tests/test_idle_unload_1157.py::test_a_lane_model_with_no_request_past_the_day_limit_is_given_back

#### Scenario: Night limit
- **WHEN** it is night
- **THEN** the limit is the router's sleep, longer than the day limit
Test: tests/test_idle_unload_1157.py::test_at_night_the_limit_is_the_router_s_own_sleep

#### Scenario: Pinned by a running eval
- **WHEN** a running eval's specs name the model
- **THEN** it is kept, and its idle time starts from the last wake that saw it named
Test: tests/test_idle_unload_1157.py::test_a_model_a_running_eval_names_is_pinned_and_its_clock_starts_when_the_run_ends

#### Scenario: Unknown use is not idle
- **WHEN** a running eval has no progress file
- **THEN** no model is idle
Test: tests/test_idle_unload_1157.py::test_an_eval_with_no_progress_file_makes_nothing_idle

#### Scenario: Another model while an eval runs
- **WHEN** an eval runs naming a different model
- **THEN** the unnamed idle model is still given back
Test: tests/test_idle_unload_1157.py::test_another_model_is_given_back_while_an_eval_runs

#### Scenario: In flight or unknown
- **WHEN** a request is in flight or the in-flight state is unknown
- **THEN** the model is kept
Test: tests/test_idle_unload_1157.py::test_a_request_in_flight_or_an_unknown_one_keeps_the_model

#### Scenario: First seen now
- **WHEN** a model is first seen loaded this wake
- **THEN** it waits a whole limit before it trips
Test: tests/test_idle_unload_1157.py::test_a_model_first_seen_now_waits_a_whole_limit

#### Scenario: A residency that ended
- **WHEN** a model was unloaded and is loaded again
- **THEN** its idle time starts over
Test: tests/test_idle_unload_1157.py::test_a_residency_that_ended_starts_over

#### Scenario: Probe and smoke traffic
- **WHEN** the only recent requests to a model are tagged watchdog or smoke
- **THEN** they do not count as use
Test: tests/test_idle_unload_1157.py::test_probe_and_smoke_requests_are_not_use

#### Scenario: What counts as served
- **WHEN** the router lists loaded, sleeping, busy and unprobeable models and mlx holds a non-boot model
- **THEN** loaded router models and the non-boot mlx model are served, each with in-flight true, false or unknown
Test: tests/test_idle_unload_1157.py::test_the_served_probe_reads_loaded_router_models_their_slots_and_a_non_boot_mlx_model

#### Scenario: Unload past the eval lock
- **WHEN** unload is taken for idle_unload
- **THEN** the router releases with no kept set and as proven idle, and mlx releases with no kept set
Test: tests/test_idle_unload_1157.py::test_unload_gives_back_a_lane_s_own_model_past_the_eval_lock

#### Scenario: An unload that did not take
- **WHEN** the same idle spell trips on four wakes
- **THEN** the first two unload and the next two notify
Test: tests/test_idle_unload_1157.py::test_a_wake_records_the_unload_and_one_that_does_not_take_is_notified

#### Scenario: A new spell
- **WHEN** a new request starts a new idle spell
- **THEN** the subject key changes, so it is unloaded afresh, while the fingerprint stays
Test: tests/test_idle_unload_1157.py::test_a_new_request_starts_a_new_spell_that_is_unloaded_afresh

#### Scenario: Evidence for the limits
- **WHEN** request spans are priced against a limit
- **THEN** each gap past the limit costs one load and each gap counts as idle loaded time up to the limit
Test: tests/test_idle_unload_1157.py::test_a_limit_costs_a_load_per_gap_past_it_and_idle_hours_up_to_it

### Requirement: memory
While a job runs, the watchdog SHALL find memory on each non-orphan top-level subject when swapouts between wakes exceed `SWAPOUT_MAX_PER_MIN` (2000 per minute) or pressure is critical.

#### Scenario: Critical pressure
- **WHEN** pressure is critical while a job runs
- **THEN** memory trips; with nothing running, or calm, it does not
Test: tests/test_watchdog.py::test_memory_trips_on_alarming_pressure_while_a_job_runs

#### Scenario: Swap growth between wakes
- **WHEN** the swapout counter grows faster than the limit since the last wake
- **THEN** memory trips, and the first wake (no earlier counter) and a slow growth do not
Test: tests/test_watchdog.py::test_memory_trips_on_swap_growth_between_wakes

#### Scenario: Critical with no swapping pauses at once, then stops
- **WHEN** pressure is critical with no swapping on three wakes
- **THEN** memory pauses the job twice then stops it, and gives back no served model
Test: tests/test_memory_warn_1082.py::test_critical_pressure_pauses_at_once_then_stops_with_no_swapping

#### Scenario: Swapping pauses at once, then stops
- **WHEN** swapouts exceed the limit on successive wakes
- **THEN** memory pauses the job at once and stops it on the third trip
Test: tests/test_memory_warn_1082.py::test_swapouts_over_the_limit_pause_at_once_then_stop

### Requirement: memory_warn
While a job runs, the watchdog SHALL find memory_warn when pressure is at warn with neither swapping nor critical pressure (an unknown swap rate counts as not swapping), and its escalation SHALL give back idle models (router residents and an unprotected mlx model that no running eval names) and SHALL never pause.

#### Scenario: Notify then unload, never pause
- **WHEN** pressure stays at warn with no swapping for five wakes
- **THEN** memory_warn notifies twice then unloads, no row pauses, and the evidence names the idle mlx model
Test: tests/test_memory_warn_1082.py::test_warn_with_no_swapping_notifies_then_unloads_and_never_pauses

#### Scenario: Unknown swap rate
- **WHEN** the swap rate is unknown
- **THEN** it is read as not swapping
Test: tests/test_memory_warn_1082.py::test_warn_with_an_unknown_swap_rate_is_not_read_as_swapping

#### Scenario: Used or served models are never idle
- **WHEN** the mlx model is protected, named by a running eval, or absent
- **THEN** it is not idle, and an unprotected unnamed router resident is
Test: tests/test_memory_warn_1082.py::test_a_model_a_running_eval_uses_or_a_lane_serves_is_never_idle

#### Scenario: An eval with no progress file
- **WHEN** a running eval has no progress file
- **THEN** nothing is idle
Test: tests/test_memory_warn_1082.py::test_an_eval_with_no_progress_file_makes_nothing_idle

#### Scenario: Unload each idle model
- **WHEN** unload is taken for memory_warn
- **THEN** each idle router model is released as proven idle and each idle mlx model is swapped back, and with none idle the outcome says so
Test: tests/test_memory_warn_1082.py::test_unload_on_warn_releases_each_idle_model_past_the_eval_lock

### Requirement: gateway_down
The watchdog SHALL find gateway_down when the loaded gateway unit's liveliness probe fails, and its restart SHALL run `launchd.sh restart gateway`, report a restart still waiting on the GPU lock after `RESTART_TIMEOUT_S` (180 s), and refuse any service other than the gateway and mlx.

#### Scenario: Failed, healthy and unloaded
- **WHEN** the probe fails, succeeds, or no gateway unit is loaded
- **THEN** gateway_down trips, does not, or is skipped
Test: tests/test_watchdog.py::test_gateway_down_trips_only_on_a_failed_probe

#### Scenario: Restart and refusal
- **WHEN** restart is taken for the gateway, then for another service
- **THEN** the gateway is restarted through launchd.sh and the other is refused without a call
Test: tests/test_watchdog.py::test_restart_runs_launchd_restart_for_the_gateway_and_refuses_an_unlisted_service

#### Scenario: Waiting on the GPU lock
- **WHEN** the restart times out
- **THEN** the outcome says it is still waiting
Test: tests/test_watchdog.py::test_restart_that_waits_on_the_gpu_lock_says_so

### Requirement: mlx_dead
The watchdog SHALL find mlx_dead when the loaded mlx unit answers its health check with 503, and SHALL restart it with `launchctl kickstart -k` without taking the GPU lock; a server that does not answer SHALL be a gap, never a restart, and a restart off macOS SHALL be refused.

#### Scenario: A dead generation thread
- **WHEN** the mlx health answers 503 on an acting wake
- **THEN** the unit is kickstarted and the row records restart with outcome `restarted mlx`
Test: tests/test_mlx_dead_912.py::test_a_stub_server_that_says_its_generation_thread_died_is_restarted_by_the_watchdog

#### Scenario: Healthy or unloaded
- **WHEN** the server is healthy, or the unit is not loaded
- **THEN** nothing is acted on, and with no unit mlx_dead is skipped
Test: tests/test_mlx_dead_912.py::test_a_healthy_or_unloaded_mlx_unit_is_left_alone

#### Scenario: No answer
- **WHEN** the mlx server refuses the connection
- **THEN** mlx_dead is skipped and nothing is restarted
Test: tests/test_mlx_dead_912.py::test_a_server_that_does_not_answer_is_not_restarted

#### Scenario: A restart that did not fix it
- **WHEN** the server stays dead for three wakes
- **THEN** the third trip notifies, escalated
Test: tests/test_mlx_dead_912.py::test_a_restart_that_did_not_fix_it_escalates_to_a_person

#### Scenario: Off macOS
- **WHEN** restart for mlx is asked on another platform
- **THEN** it is refused with no call
Test: tests/test_mlx_dead_912.py::test_restarting_mlx_off_macos_is_refused

### Requirement: gateway_degraded
The watchdog SHALL find gateway_degraded when the loaded gateway unit is marked (serve-gateway.sh could not build the served config within `GATEWAY_SERVED_WAIT_S` and serves the base config with no sohot-<lane> aliases) and the store can now build it, and its action SHALL be a restart through `launchd.sh restart gateway`; while the store still cannot build it the watchdog SHALL leave the gateway alone, and monit SHALL page the mark as `gateway-degraded`.

#### Scenario: Store back, store still down, no mark, no unit
- **WHEN** a mark exists and the served config builds, a mark exists and it does not, no mark exists, or no gateway unit is loaded
- **THEN** gateway_degraded trips, does not trip, does not trip, or is skipped
Test: tests/test_gateway_degraded_2132.py::test_the_watchdog_restarts_a_degraded_gateway_once_the_store_can_build_the_served_config

#### Scenario: Start waits, then marks
- **WHEN** serve-gateway.sh cannot build the served config
- **THEN** it retries every `GATEWAY_SERVED_POLL_S` up to `GATEWAY_SERVED_WAIT_S`, then serves the base config and writes the mark; a later successful start removes it
Test: tests/test_gateway_degraded_2132.py::test_a_store_that_never_answers_is_waited_for_a_bounded_time_then_marked

### Requirement: node_fallbacks
The watchdog SHALL find node_fallbacks on each serving node that handed back at least `FALLBACK_MAX` (20) requests in the live audit window, and a parked node SHALL yield none.

#### Scenario: At and under the limit
- **WHEN** a node handed back the limit, or one fewer
- **THEN** node_fallbacks trips, or does not
Test: tests/test_watchdog.py::test_node_fallbacks_trip_at_the_limit

#### Scenario: A parked node
- **WHEN** the node is parked
- **THEN** no fallbacks are reported and nothing trips
Test: tests/test_parked_node_1061.py::test_the_watchdog_finds_no_node_fallbacks_for_a_parked_node

### Requirement: stale_mcp
Once the live mcp unit has run at least `ORPHAN_GRACE_S`, the watchdog SHALL find stale_mcp on each other MCP server process on its port, with the command that stops it, the client sessions it still holds (or why they cannot be named) and how they refresh; it SHALL notify and never stop the server itself.

#### Scenario: An old server beside the unit
- **WHEN** an old server runs on the live unit's port
- **THEN** stale_mcp trips on it with the stop command, it is marked orphan, and the action is notify
Test: tests/test_mcp_orphans_1155.py::test_the_watchdog_reports_an_old_server_beside_the_mcp_unit_with_the_command_to_stop_it

#### Scenario: Draining after a restart
- **WHEN** the live unit is younger than the grace
- **THEN** nothing is reported
Test: tests/test_mcp_orphans_1155.py::test_a_server_draining_inside_the_grace_after_a_restart_is_not_reported

#### Scenario: Naming the clients
- **WHEN** lsof lists a client connection to the stale server
- **THEN** the evidence names that client and says how its tool list refreshes
Test: tests/test_stale_mcp_clients_1166.py::test_the_watchdog_names_the_sessions_still_on_a_stale_server_and_how_they_refresh

#### Scenario: No lsof
- **WHEN** lsof cannot be asked
- **THEN** the clients field states the gap
Test: tests/test_stale_mcp_clients_1166.py::test_without_lsof_the_clients_are_a_stated_gap_not_an_empty_list

### Requirement: Notify
Notify SHALL post one macOS desktop notification through osascript with the subject passed as argv, at most once per `NOTIFY_EVERY_S` (3600 s) per criterion, subject and machine counting only notifications shown, and SHALL say why when it fails or the platform has no notifier.

#### Scenario: The notification
- **WHEN** notify is taken on macOS
- **THEN** osascript shows title `SoHoT watchdog`, `<criterion>: <subject>` and the criterion's description, and the outcome starts `notified:`
Test: tests/test_watchdog.py::test_notify_posts_a_desktop_notification_naming_the_criterion_and_target

#### Scenario: Quotes cannot break the script
- **WHEN** the subject holds quotes and AppleScript
- **THEN** it appears only in argv, never in the script
Test: tests/test_watchdog.py::test_notify_passes_the_subject_as_argv_so_quotes_cannot_break_the_script

#### Scenario: Failure or hang
- **WHEN** osascript fails or times out
- **THEN** the outcome starts `notify failed`
Test: tests/test_watchdog.py::test_notify_says_why_when_osascript_fails_or_hangs

#### Scenario: Off macOS
- **WHEN** notify is taken on another platform
- **THEN** the outcome says notify is unavailable on that platform and nothing runs
Test: tests/test_watchdog.py::test_notify_is_unavailable_off_macos_and_says_why

#### Scenario: Held within the interval
- **WHEN** the same criterion and subject trip on wakes inside the interval
- **THEN** one notification is shown, the rest are recorded `notify held`, and after the interval it is shown again
Test: tests/test_watchdog.py::test_a_repeating_notify_is_shown_once_per_criterion_and_target_then_again_after_the_interval

#### Scenario: A failed notify does not hold
- **WHEN** a notify failed and the next trip comes inside the interval
- **THEN** the next one is shown
Test: tests/test_watchdog.py::test_a_failed_notify_does_not_hold_the_next_one

### Requirement: File
File SHALL open a GitHub issue only when `LH_WATCHDOG_FILE` is `1`, SHALL refuse a title or body holding a registered private name, and SHALL not file when an open issue already carries the finding's fingerprint.

#### Scenario: Off by default
- **WHEN** the file switch is not set
- **THEN** the outcome starts `not filed` and gh is never called
Test: tests/test_watchdog.py::test_file_is_off_until_its_own_switch_is_set

#### Scenario: A filed issue
- **WHEN** filing is on and no open issue has the fingerprint
- **THEN** an issue is created whose body carries the fingerprint
Test: tests/test_watchdog.py::test_file_creates_an_issue_carrying_its_fingerprint

#### Scenario: Privacy
- **WHEN** the body would hold a registered name
- **THEN** it is not filed and gh is never called
Test: tests/test_watchdog.py::test_the_watchdog_refuses_to_file_a_body_with_a_registered_name

#### Scenario: Dedupe
- **WHEN** an open issue already holds the fingerprint
- **THEN** the outcome names that issue and nothing is created
Test: tests/test_watchdog.py::test_file_is_deduped_against_an_open_issue_with_the_fingerprint

### Requirement: Pause through the run's own hook
Pause SHALL write the pause file, naming the criterion, inside each running eval's run directory (the subject's own and each child's), SHALL refuse a pause file outside that directory, and SHALL report pause unavailable when the subject has no progress file; the watchdog SHALL read progress files only from running runs under the runs root or an absolute `--out`.

#### Scenario: The pause file
- **WHEN** pause is taken on an eval with a progress file
- **THEN** the pause file exists in its run directory and names the criterion
Test: tests/test_memory_warn_1082.py::test_a_watchdog_pause_names_its_criterion_in_the_pause_file

#### Scenario: Outside the run directory
- **WHEN** the progress file names a pause file elsewhere
- **THEN** pause is refused and nothing is written there
Test: tests/test_watchdog.py::test_pause_refuses_a_pause_file_outside_the_run_directory

#### Scenario: No progress file
- **WHEN** pause is taken on a subject with no progress file
- **THEN** the outcome says pause is unavailable
Test: tests/test_watchdog.py::test_pause_without_a_progress_file_says_it_is_unavailable

#### Scenario: A job pauses each eval under it
- **WHEN** pause is taken on a job whose child eval has a progress file
- **THEN** the child's pause file is written
Test: tests/test_watchdog.py::test_pause_of_a_job_pauses_each_eval_under_it

#### Scenario: The real hook
- **WHEN** a real evals.run progress file is read and paused
- **THEN** the run's next case stops on the pause
Test: tests/test_watchdog.py::test_a_real_evals_run_progress_file_is_read_and_paused_through_its_own_hook

#### Scenario: Running and unknown runs
- **WHEN** run directories hold running, finished and torn progress files
- **THEN** the running one and the torn one (state unknown, #1729) are read, the finished one is not
Test: tests/test_watchdog.py::test_progress_files_are_read_from_run_directories_while_running_or_unreadable

#### Scenario: A yielding run is pausable
- **WHEN** a live run's progress file says yielding
- **THEN** it is read and paused through its pause file
Test: tests/test_run_state_1729.py::test_the_watchdog_has_a_yielding_run_to_pause

### Requirement: Lane probes each wake
Each wake SHALL send one known-answer completion to every text lane that is resident and not held, record each outcome in `lane_probes`, print one line per lane, and never print all clear while a lane is down; a cold lane or a held machine SHALL get no completion, and a probe that cannot run SHALL be a gap.

#### Scenario: A down lane is not all clear
- **WHEN** one lane answers on the first wake and is dead on the second
- **THEN** every text lane gets a row per wake, the dead lane reads up then down, all clear is printed once, and a `lane extract: down` line is printed
Test: tests/test_lane_probe_924.py::test_the_watchdog_wake_probes_every_text_lane_and_a_down_lane_is_not_all_clear

#### Scenario: A cold model
- **WHEN** the lane's model is not resident
- **THEN** the row is skipped and no completion is sent
Test: tests/test_lane_probe_924.py::test_a_cold_model_gets_no_completion

#### Scenario: A held machine
- **WHEN** this machine's lock is held
- **THEN** the local lane gets no completion
Test: tests/test_lane_probe_924.py::test_a_held_machine_gets_no_completion

#### Scenario: A wrong answer
- **WHEN** the lane answers 200 without the known answer
- **THEN** the lane is down
Test: tests/test_lane_probe_924.py::test_a_200_without_the_known_answer_is_down

#### Scenario: A dead sender
- **WHEN** the probe's own sender dies
- **THEN** the row is skipped, never down
Test: tests/test_lane_probe_924.py::test_a_probe_whose_own_sender_dies_is_skipped_never_down

#### Scenario: No answer
- **WHEN** the server never answers within the lane timeout
- **THEN** the lane is slow and is not asked again while the first request is out
Test: tests/test_lane_probe_924.py::test_a_server_that_never_answers_is_slow_and_is_not_asked_again_while_the_first_is_out

#### Scenario: Refused connection
- **WHEN** the server refuses connections
- **THEN** the lane is down with no completion sent
Test: tests/test_lane_probe_924.py::test_a_server_that_refuses_connections_is_down_without_a_completion

#### Scenario: Probe traffic is tagged
- **WHEN** a probe goes directly to a server
- **THEN** a gateway request row is written with purpose `watchdog`
Test: tests/test_lane_probe_924.py::test_a_direct_probe_is_logged_as_the_gateway_would_with_purpose_watchdog
