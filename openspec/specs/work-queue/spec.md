# Work Queue Specification

## Purpose
The shared, durable job queue (`soh jobs`, MCP media tools, planners) and the per-machine worker that runs its jobs when the gate is open, the start time has come and a lock class is free.

## Requirements

### Requirement: Adding a job records it and runs nothing
The queue SHALL store each added job as a pending row in the store's `jobs` table, stamped with the adding machine, and SHALL start nothing at add time.

#### Scenario: A job is added
- **WHEN** a caller adds a command
- **THEN** the queue holds one job in state `pending`
- **AND** the command has not run
Test: tests/test_workqueue.py::test_adding_runs_nothing

#### Scenario: The job is a store row
- **WHEN** a job is added with a title, priority and requester
- **THEN** a `jobs` row holds the argv as JSON, state `pending`, the priority, the requester and a non-null `machine_id`
- **AND** no job file is written under the queue directory
Test: tests/test_workqueue.py::test_a_job_is_a_row_in_the_store

### Requirement: A command that cannot run is refused at add
The queue MUST refuse an empty command, a command whose first word starts with `-`, and a first word that contains whitespace unless it names an existing path.

#### Scenario: A whole command line in one argument or a stray option
- **WHEN** the first argument is a whole command line, or an option the CLI did not recognise
- **THEN** add raises a ValueError naming the reason
- **AND** no job is stored
Test: tests/test_workqueue.py::test_a_command_that_cannot_run_is_refused_when_queued

#### Scenario: A real path with a space
- **WHEN** the first argument contains a space and names an existing file
- **THEN** the job is queued with that argv unchanged
Test: tests/test_workqueue.py::test_a_real_path_with_a_space_is_still_a_command

#### Scenario: An empty command
- **WHEN** add is called with no argv
- **THEN** add raises "a job needs a command"
Test: untested

### Requirement: Evals and adopt commands that would be refused at start are refused at add
The queue MUST refuse an `evals.run` command that the API credit budget refuses, and an `evals.run` repo exam larger than the screen for a candidate with no surviving repo screen, unless the requester is a re-measuring planner (`sweep`, `reverify`). It MUST refuse a `soh adopt` command whose repo challenger is unscreened. A refusal message starts "not queued:".

#### Scenario: A metered gateway eval past the budget
- **WHEN** an `evals.run` job names a metered gateway candidate whose planned spend exceeds the budget
- **THEN** add raises a ValueError naming `api_budget` and stores nothing
- **AND** a local candidate, or the same job under a larger budget, is queued
Test: tests/test_api_spend_1214.py::test_a_queued_eval_of_a_metered_alias_is_refused_past_the_budget_and_a_local_one_is_not

#### Scenario: An unscreened full repo exam
- **WHEN** an `evals.run --modality repo` job names a local candidate with no repo screen result
- **THEN** add raises "not queued: ... no repo screen result"
Test: tests/test_repo_looks_1353.py::test_a_full_repo_exam_for_an_unscreened_candidate_is_refused_at_start_and_at_queue

#### Scenario: A knob sweep or reverify of a measured model
- **WHEN** the same repo exam is added with `requested_by` a re-measuring planner
- **THEN** the job is queued pending
Test: tests/test_repo_looks_1353.py::test_a_knob_sweep_or_reverify_of_a_measured_model_is_queued_without_a_screen

#### Scenario: An unscreened repo adopt through the queue
- **WHEN** a `soh adopt` job names a repo challenger with no repo screen result
- **THEN** add raises "not queued:" with the adopt refusal
Test: untested

### Requirement: A job whose code speaks an older schema is refused at add and failed at start
The queue MUST read `SCHEMA_VERSION` as text from the nearest checkout at or above the job's cwd and refuse the job at add when it is older than the store's schema; a job that has gone stale since its add SHALL be recorded failed at start without running, with the reason in its note and log. A cwd outside any checkout, or a checkout at or ahead of the store, is accepted.

#### Scenario: The code schema is found from a subdirectory
- **WHEN** the cwd is a checkout or a directory inside one
- **THEN** `code_schema` returns that checkout's version, and None outside any checkout
Test: tests/test_jobs_schema_1348.py::test_the_code_schema_is_read_from_the_nearest_checkout

#### Scenario: A stale checkout at add
- **WHEN** a job's cwd is in a checkout two schema versions behind the store
- **THEN** add raises a ValueError naming both versions and the checkout, and nothing is pending
Test: tests/test_jobs_schema_1348.py::test_a_stale_checkout_is_refused_at_add_naming_both_versions

#### Scenario: A current, newer or plain directory
- **WHEN** the cwd's checkout is at or ahead of the store, or the cwd is in no checkout
- **THEN** the job is queued pending
Test: tests/test_jobs_schema_1348.py::test_a_current_or_newer_checkout_and_a_plain_directory_queue

#### Scenario: Stale by the time it starts
- **WHEN** the checkout's schema falls behind the store after the add
- **THEN** run_one records the job `failed` with rc None, does not call the command, and writes the reason to the note and the log
Test: tests/test_jobs_schema_1348.py::test_a_job_gone_stale_since_its_add_fails_at_start_without_running

### Requirement: The CLI runs a job in the deploy checkout unless told otherwise
`soh jobs add` SHALL choose the job's cwd as: an explicit `--cwd` (resolved); else the caller's directory when the machine has no deploy checkout or the caller is inside the deploy; else the deploy when the caller is outside git or at the deploy's commit. It MUST refuse a caller checkout at another commit, naming both commits and `--cwd`.

#### Scenario: A checkout at another commit
- **WHEN** the caller's checkout HEAD differs from the deploy's
- **THEN** `queue_cwd` raises naming both short commits and `--cwd`
Test: tests/test_jobs_cwd.py::test_a_checkout_at_another_commit_is_refused_naming_both

#### Scenario: Same commit
- **WHEN** the caller is a clone at the deploy commit
- **THEN** the job's cwd is the deploy
Test: tests/test_jobs_cwd.py::test_a_checkout_at_the_deploy_commit_runs_in_the_deploy

#### Scenario: Inside the deploy
- **WHEN** the caller is inside the deploy
- **THEN** the job runs where it was asked
Test: tests/test_jobs_cwd.py::test_inside_the_deploy_runs_where_it_was_asked

#### Scenario: Explicit cwd wins
- **WHEN** `--cwd` names a stale checkout
- **THEN** the job's cwd is that checkout
Test: tests/test_jobs_cwd.py::test_the_cli_takes_an_explicit_cwd

#### Scenario: The CLI refuses a stale checkout
- **WHEN** `soh jobs add` runs from a checkout at another commit than the deploy
- **THEN** it exits 1 and stores no job
Test: tests/test_jobs_cwd.py::test_the_cli_refuses_a_stale_checkout

### Requirement: Job ids are store-assigned, distinct and never reused
The queue SHALL take each id from the store's insert, so concurrent adders get distinct ids; a deleted highest id MUST NOT be handed out again; ids SHALL order as numbers and print zero-padded to four digits.

#### Scenario: Two processes add at once
- **WHEN** two processes each add 15 jobs concurrently
- **THEN** all 30 ids are distinct and each job keeps its requester
Test: tests/test_workqueue.py::test_concurrent_adds_from_two_processes_get_distinct_ids

#### Scenario: The highest id is deleted
- **WHEN** the newest job's row is deleted and another is added
- **THEN** the new id is one more than the deleted id
Test: tests/test_workqueue.py::test_a_deleted_highest_id_is_not_handed_out_again

#### Scenario: Ids past four digits
- **WHEN** a job 9999 exists and another is added
- **THEN** the new id is `10000` and pending order is 9999 then 10000
Test: tests/test_workqueue.py::test_ids_are_ordered_as_numbers_not_filenames

### Requirement: Run order is priority plus wait time, then the order added
The queue SHALL offer ready jobs by effective priority, a job's priority plus the hours it has waited over `queue_aging_h`, highest first; ties go to the job that began waiting first, then the lowest id. A job waits from its request, or from its `not_before` when that is later, and a pause or an rc 75 refusal keeps its request time. Only a pending job's priority MAY be changed.

#### Scenario: A low-priority job is not starved
- **WHEN** a priority -10 gpu job waits while a new priority 0 discovery step is always ready
- **THEN** the waiting job is the first ready job within ten times `queue_aging_h` of waiting
Test: tests/test_queue_aging_2438.py::test_a_waiting_p_minus_10_job_runs_within_a_bounded_number_of_steps_of_always_ready_discovery

#### Scenario: Ties and requeues
- **WHEN** jobs have equal effective priority, or a discovery step is requeued behind older jobs of its priority
- **THEN** the job that began waiting first runs first and the requeued step goes to the back
Test: tests/test_queue_aging_2438.py::test_equal_effective_priority_goes_to_the_job_that_began_waiting_first_not_the_lower_id

#### Scenario: An rc 75 job keeps its place
- **WHEN** an eval item ends rc 75 and another job was queued after it
- **THEN** the eval resumes before the later job
Test: tests/test_queue_aging_2438.py::test_an_rc_75_item_end_keeps_its_place_ahead_of_a_job_queued_after_it

#### Scenario: The weekly canary is a dated job
- **WHEN** the worker takes its turn on the scheduler
- **THEN** one canary job waits, due at the next canary weekday and hour
Test: tests/test_queue_aging_2438.py::test_the_canary_is_queued_once_as_a_job_dated_for_the_next_saturday_hour

#### Scenario: Age and effective priority are shown
- **WHEN** `soh jobs list` or the status page lists a pending job
- **THEN** its wait and effective priority are shown
Test: tests/test_queue_aging_2438.py::test_jobs_list_shows_each_pending_jobs_age_and_effective_priority

#### Scenario: Insertion order
- **WHEN** three equal-priority jobs are queued and the worker runs
- **THEN** they run in the order added and each is `done`
Test: tests/test_workqueue.py::test_jobs_run_in_the_order_they_were_added

#### Scenario: A higher priority goes first
- **WHEN** jobs a and b at priority 0 and c at priority 5 are queued
- **THEN** they run c, a, b
Test: tests/test_workqueue.py::test_higher_priority_runs_first_and_ties_keep_their_order

#### Scenario: Reprioritising
- **WHEN** a pending job's priority is raised, and later a finished job's priority is set
- **THEN** the raised job moves ahead, and the finished job is refused with "is done"
Test: tests/test_workqueue.py::test_a_pending_job_can_be_reprioritised_and_a_finished_one_cannot

#### Scenario: Priority through the CLI
- **WHEN** `soh jobs priority <id> <n>` is run, or run without the number
- **THEN** the job's priority is n, and the short form exits 1
Test: tests/test_workqueue.py::test_priority_through_the_cli

### Requirement: A job may name its earliest start
The queue SHALL store an optional `not_before`. A start spec SHALL be: empty or `night` for none; `HH:MM` for its next local occurrence at or after now; a local `YYYY-MM-DD HH:MM[:SS]` (or with `T`) for that exact time. A dated start in the past, an out-of-range time and any other text MUST be refused.

#### Scenario: Clock times
- **WHEN** `16:30` and `14:00` are given at 15:00
- **THEN** they mean today 16:30 and tomorrow 14:00, an empty spec is None, and `25:00` is refused
Test: tests/test_workqueue_start_900.py::test_a_clock_time_already_past_today_means_tomorrow

#### Scenario: A dated start
- **WHEN** `2026-10-18 21:00` or `2026-10-18T21:00` is given two days earlier
- **THEN** the start is exactly that local time
Test: tests/test_workqueue_start_900.py::test_a_dated_start_is_that_exact_local_time

#### Scenario: Seconds and the ISO T
- **WHEN** the dated start carries seconds
- **THEN** it is accepted as the same time
Test: tests/test_workqueue_start_900.py::test_a_dated_start_takes_seconds_and_the_iso_t

#### Scenario: A past or invalid date
- **WHEN** a dated start is before now, or month 13
- **THEN** it is refused, the past one naming "past"
Test: tests/test_workqueue_start_900.py::test_a_dated_start_in_the_past_is_refused

#### Scenario: The CLI takes and lists a start
- **WHEN** `soh jobs add --night` and `--not-before 16:45` are run at 15:00, and `--not-before noon`
- **THEN** the first has no start and says --night is ignored, the second shows 16:45, `noon` exits non-zero, and the listing says "from 2026-10-16 16:45", "1 waiting for their start time" and the contention gate's state
Test: tests/test_workqueue_start_900.py::test_the_cli_ignores_night_takes_not_before_and_lists_the_start

#### Scenario: An MCP job with a start
- **WHEN** MCP images are requested with start `night` and `16:45` at 15:00, and a video with start `later`
- **THEN** the first has no start, the second waits for 16:45 and its status says so, and the video is refused naming HH:MM
Test: tests/test_workqueue_start_900.py::test_an_mcp_job_with_a_start_says_it_waits_for_it

### Requirement: Night is no start
Since the contention gate replaced the night rule, the start spec `night` SHALL mean no start at any hour, and the queue SHALL have no night window.

#### Scenario: Any hour
- **WHEN** `night` is given at 15:00, 08:00, 23:00 or 03:00
- **THEN** the start is None, and the queue has no night_start, next_night or night_window
Test: tests/test_workqueue_start_900.py::test_night_is_no_start_at_any_hour

### Requirement: --night is ignored and an explicit start kept
The CLI SHALL accept `--night` wherever the options are written, say it is ignored, and keep `--not-before WHEN` as given.

#### Scenario: Both options
- **WHEN** `--night --not-before` names a dated or a clock start, before or after the action word
- **THEN** not_before is that start and the job has no night gate
Test: tests/test_workqueue_start_900.py::test_night_with_a_start_keeps_the_start_alone

### Requirement: A job runs only once its start has come
The worker SHALL start only pending jobs that are due, in run order, so a later due job runs while an earlier one waits; the service SHALL not consult the gate while no job is due.

#### Scenario: A night job queued by day
- **WHEN** a job queued for the night and one for 16:45 are queued at 15:00
- **THEN** the night job runs at 15:00 and the 16:45 job runs at 16:45
Test: tests/test_workqueue_start_900.py::test_a_job_queued_for_the_night_at_15_runs_at_15_and_a_clock_start_still_waits

#### Scenario: Nothing due
- **WHEN** the only job is not due
- **THEN** one pass of the service never asks the gate and the job stays pending
Test: tests/test_workqueue_start_900.py::test_the_worker_does_not_wake_for_a_job_that_is_not_due

### Requirement: One owner hold, by scope
The owner's hold SHALL be one row per hold in `holds`, its kind the scope: `benchmarks` holds measurement jobs, sweeps, reverifies and fetches; `gpu` holds every batch GPU job and deploy and pauses a running one. `soh hold status` SHALL show every scope in force; a bare `soh hold release` SHALL be refused while more than one scope is held, so one release never lifts another; an unknown scope SHALL be refused. A `queue/hold` file left by `soh gate hold` SHALL read as a gpu hold until `soh hold release gpu` removes it, and `soh gate hold|release` SHALL name `soh hold gpu`.

#### Scenario: Each scope holds its own jobs
- **WHEN** benchmarks are held, then gpu too, then gpu is released
- **THEN** only the measurement job waits, then no GPU job starts, then the GPU job starts and the measurement job still waits
Test: tests/test_hold_scopes_1558.py::test_each_scope_holds_its_own_jobs

#### Scenario: A bare release with both held
- **WHEN** both scopes are held and the owner releases with no scope
- **THEN** it is refused naming both, and releasing gpu leaves benchmarks held
Test: tests/test_hold_scopes_1558.py::test_a_bare_release_is_refused_while_both_scopes_are_held

#### Scenario: A hold file from before
- **WHEN** a `queue/hold` file is left by `soh gate hold`
- **THEN** it holds GPU work until released, and the release removes it
Test: tests/test_hold_scopes_1558.py::test_a_hold_file_left_by_soh_gate_hold_still_holds_gpu_work_until_released

### Requirement: GPU jobs and deploys wait for the contention gate
A GPU job or a deploy SHALL start only when no owner hold of scope `gpu` (`soh hold gpu`) is in force, memory pressure is normal and no client request the gateway answered (purpose work or unknown) ended inside the last `contention_idle` seconds; a held deploy SHALL let nothing start ahead of it, a cloud job and a job a client waits on (requested through the MCP) SHALL never be held, and the worker SHALL say each change of the gate's decision once.

#### Scenario: Memory pressure
- **WHEN** a GPU job is pending at memory warn, then at normal
- **THEN** it does not start, then it runs
Test: tests/test_contention_1509.py::test_high_memory_pressure_keeps_a_gpu_job_from_starting

#### Scenario: A served client
- **WHEN** a client was served a minute ago and a GPU job and a deploy are pending
- **THEN** neither starts until the idle window has passed, the deploy first
Test: tests/test_contention_1509.py::test_a_served_client_holds_gpu_jobs_and_deploys_until_the_lanes_are_idle

#### Scenario: SoHoT's own traffic
- **WHEN** the only recent request is an eval, smoke, watchdog, discover or internal one
- **THEN** the GPU job starts
Test: tests/test_contention_1509.py::test_soh_s_own_traffic_never_holds_the_gate

#### Scenario: A job a client waits on
- **WHEN** a client was just served and a batch job and an MCP image job are pending
- **THEN** the image job starts
Test: tests/test_contention_1509.py::test_a_job_a_client_waits_on_is_serving_and_never_held

#### Scenario: Each decision said once
- **WHEN** the gate is asked twice while open, then once at memory warn
- **THEN** two lines are said: open, then closed naming the pressure
Test: tests/test_contention_1509.py::test_the_gate_says_each_change_of_decision_once

### Requirement: A job paused for contention waits again and resumes
When a job exits paused and the watchdog paused it for contention since it started, the queue SHALL return it to pending, appending to its log, so it resumes when the gate opens; a bare evals.run SHALL resume from its stored run (`--out <dir> --resume`); a job paused for any other reason, or whose command queued a pending job with the same command, SHALL stay paused.

#### Scenario: Pause and resume
- **WHEN** a client is served while a batch GPU job runs, the watchdog pauses it and it exits paused
- **THEN** the job is pending with a note, does not start while the lanes are busy, then runs to done with both parts in its log
Test: tests/test_contention_1509.py::test_served_traffic_during_a_gpu_job_pauses_it_at_a_checkpoint_and_it_resumes_when_idle

#### Scenario: Another reason
- **WHEN** the job exits paused after a long_run pause
- **THEN** it stays paused
Test: tests/test_contention_1509.py::test_a_job_paused_for_anything_else_stays_paused

#### Scenario: Its own continuation
- **WHEN** the paused job's command queued a pending job with the same command
- **THEN** the paused job stays paused and only the continuation is pending
Test: tests/test_contention_1509.py::test_a_command_that_queued_its_own_continuation_is_left_paused

#### Scenario: A bare eval
- **WHEN** a paused evals.run job stored a run
- **THEN** it waits again with `--out <that run's dir> --resume`
Test: tests/test_contention_1509.py::test_a_paused_bare_eval_resumes_from_its_stored_run

### Requirement: The gate is the pause flag and memory pressure
`gate()` SHALL be closed while the queue's pause flag exists or memory pressure is alarming, and open otherwise, including when pressure is unknown. The worker SHALL check it before each start and MUST NOT stop a running job when it closes.

#### Scenario: Pause and resume
- **WHEN** the queue is paused, then resumed
- **THEN** the gate is closed with "paused (soh jobs resume)", then open
Test: tests/test_workqueue.py::test_pause_closes_the_gate_and_resume_opens_it

#### Scenario: Memory pressure
- **WHEN** pressure is at warn
- **THEN** the gate is closed naming memory pressure, and the service runs nothing
Test: tests/test_workqueue.py::test_the_worker_runs_nothing_under_memory_pressure

#### Scenario: Unknown pressure
- **WHEN** the pressure level cannot be read
- **THEN** the gate is open
Test: tests/test_workqueue.py::test_unknown_pressure_does_not_block

#### Scenario: Calm pressure
- **WHEN** pressure is normal and a job is ready
- **THEN** one service pass runs it to `done`
Test: tests/test_workqueue.py::test_the_worker_runs_the_queue_when_memory_is_calm

#### Scenario: The gate closes mid-queue
- **WHEN** the gate is open for the first start and closed for the second
- **THEN** the first job is done and the second stays pending
Test: tests/test_workqueue.py::test_a_closing_gate_stops_the_next_job_not_the_running_one

### Requirement: Pause and resume through the CLI
`soh jobs pause` and `soh jobs resume` SHALL set and clear the pause flag and report the gate; any further arguments to them are ignored, except that `-h` or `--help` anywhere after any action but `add`, or before `add`'s command, SHALL print the help and change nothing.

#### Scenario: Pause, list, resume
- **WHEN** the operator pauses, adds a job, lists, then resumes
- **THEN** pause reports paused true, the listing shows the job pending with the gate closed, and resume reports paused false
Test: tests/test_workqueue.py::test_pause_resume_and_list_through_the_cli

#### Scenario: A help flag after the action
- **WHEN** `soh jobs pause --help`, `soh jobs resume --help`, `soh jobs add --help` or `soh jobs cancel <id> --help` is run
- **THEN** it prints the help and the pause flag and the queue are unchanged, while `soh jobs add -- echo --help` still queues `echo --help`
Test: tests/test_workqueue.py::test_a_help_flag_after_the_action_prints_help_and_changes_nothing

### Requirement: Quiesce pauses and waits for running work
`quiesce()` SHALL set the pause flag, wait until no runner holds the runner lock, and return whether the queue was already paused, leaving it paused.

#### Scenario: Not paused before
- **WHEN** quiesce runs while a job runs for two more checks
- **THEN** it sleeps twice, returns False and leaves the queue paused
Test: tests/test_workqueue.py::test_quiesce_waits_for_the_running_job_and_reports_it_was_not_paused

#### Scenario: Already paused
- **WHEN** the operator had paused the queue
- **THEN** quiesce returns True and the queue stays paused
Test: tests/test_workqueue.py::test_quiesce_keeps_the_owners_pause

### Requirement: One runner per machine, holding no machine lock
Only the holder of the queue's runner lock SHALL work the queue; a second runner MUST return without running anything. The runner MUST NOT hold the GPU lock around a job; each command takes the locks it needs.

#### Scenario: A second runner
- **WHEN** the runner lock is held and run_pending is called
- **THEN** it returns an empty list and `running()` is true until the lock is released
Test: tests/test_workqueue.py::test_only_one_runner_works_the_queue

#### Scenario: The GPU lock is free inside a job
- **WHEN** a job probes the GPU lock
- **THEN** it can take it, and the held-lock marker is unset in its environment
Test: tests/test_workqueue.py::test_a_job_does_not_hold_the_machine_lock_for_its_whole_run

### Requirement: A worker runs only its own machine's jobs and claims each once
On a shared store, a worker SHALL see pending jobs stamped with its machine or with no machine, and SHALL claim a job in one update guarded by state `pending`, stamping its machine, so a job runs once.

#### Scenario: Another machine's job
- **WHEN** a pending job is stamped with another machine
- **THEN** this worker runs nothing, and runs it once it is stamped with this machine
Test: tests/test_workqueue.py::test_another_machines_job_is_not_run_here

#### Scenario: Two workers, one unowned job
- **WHEN** two machines both see the same unowned pending job and both call run_one
- **THEN** the command runs exactly once
Test: tests/test_shared_store_703.py::test_two_workers_on_one_store_run_an_unowned_job_once

#### Scenario: The claimer is stamped
- **WHEN** another machine claims an unowned job
- **THEN** the job's machine_id is that machine
Test: tests/test_shared_store_703.py::test_a_claimed_job_is_stamped_with_the_machine_that_runs_it

### Requirement: A runner retakes its own interrupted jobs at start
When it takes the runner lock, a worker SHALL treat every job this machine claimed that is still `running` as lost by its worker: one whose process still runs SHALL be watched under a new lease until it exits; an eval that stored a run SHALL go back to pending with `--out <run> --resume`; any other SHALL be `failed` with note "interrupted; add it again to retry". It MUST leave running jobs of other machines, unowned running jobs, and everything on a machine with no machines row untouched.

#### Scenario: An eval that stored a run
- **WHEN** a gone worker's eval job stored a run and its process is gone
- **THEN** it is pending again with `--out` and `--resume`, while a non-eval beside it is failed
Test: tests/test_queue_leases_1558.py::test_a_gone_workers_eval_that_stored_a_run_waits_again_to_resume_it

#### Scenario: A job still running
- **WHEN** a gone worker's job still has a live process
- **THEN** it stays running under a lease on its class until the process exits, and is settled then
Test: tests/test_queue_leases_1558.py::test_a_job_a_gone_worker_left_running_is_watched_under_a_lease_not_failed

#### Scenario: Cut off by a reboot
- **WHEN** this machine's job is left `running` and the worker starts
- **THEN** it is `failed` with "interrupted" in its note and is not rerun
Test: tests/test_workqueue.py::test_a_job_cut_off_mid_run_is_not_silently_rerun

#### Scenario: Another machine's running job
- **WHEN** a job stamped with machine A is running and machine B's worker starts
- **THEN** the job stays `running`
Test: tests/test_shared_store_703.py::test_recover_on_one_machine_leaves_another_machines_stamped_running_job

#### Scenario: An unowned running job
- **WHEN** a running job has no machine and another machine's worker starts
- **THEN** the job stays `running`
Test: tests/test_shared_store_703.py::test_recover_does_not_fail_an_unowned_running_job

#### Scenario: A machine with no row
- **WHEN** recovery runs on a machine with no machines row
- **THEN** nothing is failed
Test: tests/test_shared_store_703.py::test_a_machine_with_no_machines_row_recovers_nothing

### Requirement: Each job has a lock class read from evals.run
The queue SHALL class a job `cloud` (the `network` resource class) when `evals.run.argv_lock_kind` of its argv is a cloud lock kind (every candidate hosted), and `gpu` otherwise, including any non-eval command, `--compare`, an argv that does not parse, or any exception, unless the job declared a class or is a download.

#### Scenario: Classes by argv
- **WHEN** jobs are an all-hosted eval (by module or script path), a local or mixed eval, a compare, an unparseable eval, and a non-eval command
- **THEN** the all-hosted ones are `cloud` and the rest `gpu`
Test: tests/test_worker_cloud_1153.py::test_a_job_needs_the_lock_evals_run_would_take

#### Scenario: One rule, no copy
- **WHEN** `evals.run.lock_kind` is replaced to answer cloud
- **THEN** a local eval job is classed `cloud`
Test: tests/test_worker_cloud_1153.py::test_the_class_is_read_from_evals_run_lock_kind_not_a_copy

### Requirement: Every running item holds a lease
A queued job SHALL run only under a lease on its resource class in the store's `leases` table (holder, beat, expiry), taken when it is claimed, beaten every third of `item_lease.TTL_S` while it runs and released when it ends; a lease nobody beats SHALL lapse at its expiry. A class at capacity SHALL take no further lease, two takers racing for the last place SHALL never both win, and a job refused a lease SHALL go back to pending. A delegation's serving lease SHALL be a `serving` row in the same table; a store that does not answer SHALL leave the delegation unleased, never refused.

#### Scenario: A running job's lease
- **WHEN** a job runs
- **THEN** a lease on its class names it while it runs and is released after
Test: tests/test_queue_leases_1558.py::test_a_running_job_holds_a_lease_on_its_class_until_it_ends

#### Scenario: Capacity
- **WHEN** the gpu lease is held
- **THEN** a second gpu lease is refused, a network lease is not, and the gpu lease is free once released
Test: tests/test_queue_leases_1558.py::test_a_class_at_capacity_takes_no_second_lease_until_the_first_is_released

#### Scenario: A race for the last place
- **WHEN** six takers race for the one gpu place
- **THEN** exactly one wins
Test: tests/test_queue_leases_1558.py::test_two_takers_racing_for_the_last_place_never_both_win

#### Scenario: A lapsed lease
- **WHEN** nobody beats a lease past its expiry
- **THEN** it is no longer live, a late beat does not revive it, and its place is free
Test: tests/test_queue_leases_1558.py::test_a_lease_nobody_beats_lapses_and_frees_its_place

#### Scenario: Refused a lease
- **WHEN** the gpu class is leased outside this worker
- **THEN** a gpu job does not run and is pending again, its note saying why
Test: tests/test_queue_leases_1558.py::test_a_job_whose_class_is_leased_elsewhere_goes_back_to_pending

#### Scenario: A delegation's lease
- **WHEN** a delegation takes, serves and drops its lease
- **THEN** it is a serving row while held and gone after
Test: tests/test_queue_leases_1558.py::test_a_delegations_serving_lease_is_a_row_beside_the_jobs

#### Scenario: No store
- **WHEN** the store does not answer a delegation
- **THEN** the delegation goes on unleased and says why
Test: tests/test_queue_leases_1558.py::test_serving_goes_on_unleased_when_the_store_will_not_answer

### Requirement: A gpu job is admitted before it loads
A gpu job SHALL start only at normal memory pressure and when each local candidate's model is resident or their summed need (a measured peak, else weights and recorded KV on disk) fits the least of what is free after the reserve and the pinned set, and what the ceiling leaves after every live lease's `mem_gb`. A refused job SHALL stay pending with a note naming the need, the room and why, as a harness limit, while other classes still start. A job nothing prices SHALL be admitted and say so. An admitted job's lease SHALL record its need.

#### Scenario: Too big for now
- **WHEN** a gpu job needs more than is admissible, then room frees
- **THEN** it waits with the numbers in its note, then starts
Test: tests/test_admission_1558.py::test_a_job_whose_model_does_not_fit_waits_with_the_numbers_and_starts_once_it_fits

#### Scenario: The ledger
- **WHEN** a live lease was admitted to load more than the job's room leaves
- **THEN** a job that fits only without it is refused, naming what is leased, and a small one is admitted
Test: tests/test_admission_1558.py::test_the_ledger_counts_what_live_leases_were_admitted_to_load

#### Scenario: Resident
- **WHEN** the job's model is resident and free memory is short
- **THEN** it is admitted
Test: tests/test_admission_1558.py::test_a_resident_model_is_admitted_whatever_its_size

#### Scenario: Unpriced
- **WHEN** nothing prices a job
- **THEN** it is admitted, saying so
Test: tests/test_admission_1558.py::test_an_unpriced_job_is_admitted_and_says_so

#### Scenario: Pressure
- **WHEN** memory pressure is not normal
- **THEN** nothing is admitted
Test: tests/test_admission_1558.py::test_memory_pressure_admits_nothing

#### Scenario: Recorded on the lease
- **WHEN** a priced job is admitted
- **THEN** its lease records its need
Test: tests/test_admission_1558.py::test_an_admitted_job_records_what_it_was_admitted_to_load_on_its_lease

#### Scenario: Other classes go on
- **WHEN** a gpu job is refused for memory and a download is queued
- **THEN** the download runs
Test: tests/test_admission_1558.py::test_a_refused_gpu_job_does_not_hold_up_a_network_job

### Requirement: A job declares a resource class, each with a capacity
A job SHALL need one resource class of `gpu`, `network`, `disk` and `cpu` (resources.CLASSES): the one it declared with `soh jobs add --resource`, else a deploy is `deploy`, an all-hosted eval or a `soh fetch` is `network`, and any other command is `gpu`. The worker SHALL run at most capacity jobs of each class at once (gpu 1, network the `cloud_evals` slots, disk 1, cpu 1), and an unknown class SHALL be refused when the job is added. Each job SHALL run under an executor (executors.for_job), the host's process group until containers can hand GPU work to it.

#### Scenario: Classed by its command
- **WHEN** a job declares no class
- **THEN** a local eval is gpu, an all-hosted eval and a fetch are network, a deploy is deploy
Test: tests/test_resource_classes_1508.py::test_a_job_that_declares_nothing_is_classed_by_its_command

#### Scenario: A declared class
- **WHEN** a job declares disk, or an unknown class
- **THEN** it is disk, and the unknown one is refused
Test: tests/test_resource_classes_1508.py::test_a_declared_class_wins_over_the_command_and_an_unknown_one_is_refused

#### Scenario: A gpu job and a network job together
- **WHEN** a gpu job runs and a second gpu job and a download are queued
- **THEN** the download runs to done beside it and the second gpu job waits
Test: tests/test_resource_classes_1508.py::test_a_gpu_job_and_a_network_job_run_together_and_two_gpu_jobs_never_do

#### Scenario: A class at capacity
- **WHEN** a disk job runs and a second disk job and a cpu job are queued
- **THEN** the cpu job runs and the second disk job waits for the first
Test: tests/test_resource_classes_1508.py::test_a_class_at_capacity_waits_while_another_class_starts

#### Scenario: Through its executor
- **WHEN** a job runs
- **THEN** its executor runs it and stops what it left
Test: tests/test_resource_classes_1508.py::test_a_job_runs_under_its_executor_which_cancel_also_stops

### Requirement: One GPU job at a time, cloud jobs beside it in free slots
The worker SHALL run at most one `gpu` job and up to the cloud slot count of `cloud` jobs at once, where a slot held outside the queue counts as taken; it SHALL start the first ready job in run order whose class is free and look for another every few seconds while jobs run. A job that raises in the worker SHALL stop new starts and be raised after the jobs beside it finish.

#### Scenario: A cloud job beside a GPU job
- **WHEN** a GPU job runs and a second GPU job and a cloud job are queued
- **THEN** the cloud job runs to done while the GPU job runs, and the second GPU job waits until the first ends
Test: tests/test_worker_cloud_1153.py::test_with_a_gpu_job_running_a_cloud_job_starts_and_a_gpu_job_does_not

#### Scenario: Slots fill in priority order
- **WHEN** one cloud slot exists and a low and a high priority cloud job are queued behind a GPU job
- **THEN** the high one starts beside the GPU job and the low one waits for the slot
Test: tests/test_worker_cloud_1153.py::test_cloud_jobs_fill_the_free_slots_in_priority_order

#### Scenario: A slot held outside the queue
- **WHEN** the only cloud slot is held by another process
- **THEN** the cloud job stays pending, the worker returns, and the job runs once the slot is free
Test: tests/test_worker_cloud_1153.py::test_a_cloud_slot_held_outside_the_queue_keeps_a_cloud_job_waiting

#### Scenario: A worker error
- **WHEN** starting a cloud job raises while a GPU job runs
- **THEN** run_pending raises it after the GPU job ends, and nothing else starts
Test: tests/test_worker_cloud_1153.py::test_a_job_that_breaks_the_worker_is_raised_after_the_jobs_beside_it_finish

#### Scenario: The current job is the GPU one
- **WHEN** a GPU job and a newer cloud job both run
- **THEN** `current()` is the GPU job
Test: tests/test_worker_cloud_1153.py::test_current_is_the_gpu_job_and_the_probe_spares_every_running_jobs_models

### Requirement: A job's exit code sets its final state
run_one SHALL record rc 0 as `done`, the evals pause code (75) as `paused`, and any other rc as `failed`; a command that cannot be started SHALL be recorded with rc 127 and "could not start" in its log; a job whose cancel flag is set when it exits SHALL be `cancelled`. `paused` is final for the queue: nothing requeues it.

#### Scenario: 75, 1 and 0
- **WHEN** three jobs exit 75, 1 and 0
- **THEN** they are `paused`, `failed` and `done`, and the listing shows the first as paused
Test: tests/test_confirm_resume_1357.py::test_the_queue_records_exit_75_as_paused_and_lists_it

#### Scenario: A failure does not stop the queue
- **WHEN** a job exits 3 after printing, then another job is queued behind it
- **THEN** the first is `failed` rc 3 with its output in the log and the second is `done`
Test: tests/test_workqueue.py::test_a_failed_job_is_recorded_and_the_rest_still_run

#### Scenario: A paused job's continuation
- **WHEN** a queued confirmation pauses and its command queues a continuation, which the next job runs
- **THEN** the first job is `paused` with rc 75 and the continuation is `done`
Test: tests/test_confirm_resume_1357.py::test_a_paused_confirmation_is_paused_queues_its_continuation_and_the_next_job_resumes_it

#### Scenario: A command that cannot be started
- **WHEN** the job's executable does not exist
- **THEN** the job is `failed` with rc 127 and "could not start" in its log
Test: untested

### Requirement: A job runs as its own process group and leaves nothing behind
run_one SHALL start each job as the leader of a new process group with stderr merged into the job log, record its pid where cancel finds it, and after the leader exits stop whatever of its group is still running, noting it in the log.

#### Scenario: A child left holding a lock
- **WHEN** a job starts a grandchild holding a lock and exits
- **THEN** the lock is free afterwards, the job is `done`, and the log says it stopped processes the job left running
Test: tests/test_stop_group_677.py::test_a_job_that_leaves_a_child_holding_the_lock_does_not_keep_it

### Requirement: Stopping a process group terminates, waits, then kills
`stop_group(pid)` SHALL return `gone` if no member can take a signal, else send SIGTERM to the group, wait up to the grace, and return `term` if it emptied or SIGKILL it and return `kill`. A group of only zombies, or one whose kill raises EPERM with every member a zombie, SHALL count as stopped; a member still inside exit counts as alive.

#### Scenario: An unreaped leader
- **WHEN** the leader has exited unreaped and a grandchild lives
- **THEN** stop_group stops the group without raising
Test: tests/test_stop_group_677.py::test_a_group_whose_leader_exited_unreaped_is_stopped_without_raising

#### Scenario: The caller's own leader
- **WHEN** the caller passes its own Popen
- **THEN** the leader is reaped while the group stops
Test: tests/test_stop_group_677.py::test_the_caller_s_own_leader_is_reaped_while_its_group_stops

#### Scenario: A member that ignores TERM
- **WHEN** a grandchild ignores SIGTERM
- **THEN** it is killed after the grace
Test: tests/test_stop_group_677.py::test_a_grandchild_that_ignores_term_is_killed_after_the_grace

#### Scenario: Linux zombies
- **WHEN** every member of the group is a zombie in /proc
- **THEN** the group reads as stopped
Test: tests/test_stop_group_677.py::test_linux_reads_a_group_of_zombies_as_stopped

#### Scenario: macOS member inside exit
- **WHEN** a member is not yet a zombie
- **THEN** the group reads as alive
Test: tests/test_stop_group_677.py::test_macos_reads_a_member_inside_exit_as_alive

### Requirement: Cancel records a pending job cancelled and stops a running one
`soh jobs cancel <id>` SHALL keep a pending job's row and record it `cancelled` with a finish time and a note, so it never starts and every reader of its state sees `cancelled`; for a running job with a live process on this machine it SHALL set the cancel flag, stop the job's process group with the grace, and record the job `cancelled` with a note saying how it stopped. It MUST refuse a running job with no process here, and any job that is neither pending nor running.

#### Scenario: Cancel a pending job
- **WHEN** a pending job is cancelled and the worker runs
- **THEN** the job is `cancelled` with a finish time, no start and a note, it never runs, and a second cancel is refused naming its state
Test: tests/test_workqueue.py::test_a_cancelled_pending_job_is_kept_and_recorded_cancelled_and_never_runs

#### Scenario: Cancel a running job and its children
- **WHEN** a running job with a grandchild is cancelled with a short grace
- **THEN** the job is `cancelled` with a note and a finish time, the leader and grandchild are gone, and the worker thread ends
Test: tests/test_workqueue.py::test_cancel_stops_a_running_job_and_its_children_and_records_it

#### Scenario: A finished job
- **WHEN** a done job is cancelled
- **THEN** cancel raises naming its state
Test: tests/test_workqueue.py::test_cancel_refuses_a_finished_job

#### Scenario: Running elsewhere
- **WHEN** a job is `running` with no live pid on this machine
- **THEN** cancel raises "no process"
Test: tests/test_workqueue.py::test_cancel_refuses_a_running_job_with_no_process_on_this_machine

### Requirement: A job's state moves only by one transition table, each move a compare-and-swap
harness/job_state.py SHALL hold the only table of legal `jobs.state` moves, each with the reasons it may carry, and every state write SHALL be one UPDATE guarded by the state it leaves that also writes `jobs.reason`; nothing leaves `done`, `failed`, `cancelled` or `paused`. A running job's exit SHALL be chosen from its flag files and rc in one order (cancel, deploy stop, deploy hand-off, rc 0 or other, then for rc 75 the item flag, the deploy pause flag, a contention pause, else `paused`), and its flag files SHALL be cleared when it leaves running. A job's pid file SHALL name its process only while that pid leads its own process group.

#### Scenario: A cancel racing a natural exit
- **WHEN** a job's process exits 0 and the worker records it `done` before the cancel stops a process already gone
- **THEN** the job stays `done` with rc 0
Test: tests/test_job_state_1728.py::test_a_cancel_racing_a_natural_exit_cannot_turn_done_into_cancelled

#### Scenario: An illegal move
- **WHEN** a move out of a terminal state, or with a reason its move does not carry, is asked
- **THEN** it is refused and nothing is written
Test: tests/test_job_state_1728.py::test_an_illegal_move_is_refused_and_writes_nothing

#### Scenario: A second writer
- **WHEN** two writers move the same running job
- **THEN** the second finds it no longer running and writes nothing
Test: tests/test_job_state_1728.py::test_a_second_writer_of_the_same_move_loses

#### Scenario: Flag precedence
- **WHEN** a job exits with any set of cancel, stop, item and deploy flags and any rc
- **THEN** it moves as the order above says
Test: tests/test_job_state_1728.py::test_an_exit_moves_by_flag_precedence_then_rc

#### Scenario: A reused pid
- **WHEN** a job's pid file names a live process that leads no process group
- **THEN** it is not the job's process
Test: tests/test_job_state_1728.py::test_a_live_pid_that_leads_no_group_is_not_the_jobs_process

### Requirement: A job's environment names it so its runs link back
run_one SHALL set `LH_JOB_ID` to the job id in the command's environment, and a run stored under that variable SHALL be linked to the job; a run stored with no or an unknown job id SHALL link to none.

#### Scenario: An eval run inside a job
- **WHEN** a job stores a run
- **THEN** the job lists that run id and a plain job lists none
Test: tests/test_workqueue.py::test_a_job_that_ran_evals_links_to_its_run

#### Scenario: A run outside any job
- **WHEN** a run is stored with no job id, or an id with no job
- **THEN** link_run returns false and the run's job_id stays null
Test: tests/test_workqueue.py::test_a_run_stored_outside_any_job_links_to_none

### Requirement: Durations come from this machine's finished jobs
`durations(title)` SHALL return the seconds of each `done` job with that title stamped with this machine, excluding unstamped jobs, or every machine's when asked for anywhere.

#### Scenario: Another machine's runs
- **WHEN** this machine and another both finished a job of the title
- **THEN** only this machine's duration is returned
Test: tests/test_machine_host.py::test_durations_are_this_machines_only

#### Scenario: Unstamped jobs
- **WHEN** one of two finished jobs has no machine
- **THEN** only the stamped one is counted
Test: tests/test_machine_host.py::test_jobs_with_no_machine_are_not_counted_as_this_ones

### Requirement: The listing shows every job, its start and the lock it holds
`soh jobs list` SHALL print running jobs, then pending ones in run order with any start not yet due, then done, paused, failed and cancelled jobs; it SHALL name the lock each running job holds and every lock held by no running job.

#### Scenario: A cancelled job is listed
- **WHEN** a job is recorded cancelled
- **THEN** the listing shows it as cancelled
Test: tests/test_workqueue.py::test_the_listing_shows_a_cancelled_job

#### Scenario: Locks by job
- **WHEN** a running job holds a cloud slot and a GPU holder names a job that is not running
- **THEN** the running job is shown holding the cloud lock and the GPU holder is listed as outside the queue
Test: tests/test_cloud_lock_1135.py::test_soh_jobs_names_the_lock_a_running_job_holds

#### Scenario: The CLI keeps the command's own options
- **WHEN** `soh jobs add --title T --json -- echo --title x -- y` is run
- **THEN** the title is T and the argv is `echo --title x -- y`
Test: tests/test_workqueue.py::test_the_command_keeps_its_own_separators_and_flags

### Requirement: Old job files are imported once
At migration the queue SHALL import each readable pre-store job file into a row with its id, fields and requester `migration`, link runs named in its log, skip unreadable files and ids already present, and leave the files in place.

#### Scenario: Import and re-import
- **WHEN** three old job files and one bad file are present at migration, and import runs again later
- **THEN** three jobs exist with their fields and run link, the next id follows the highest, and the second import adds nothing
Test: tests/test_workqueue.py::test_the_migration_imports_old_job_files_once_and_links_their_runs
