# Implementation record

Strict check, re-run after the 8.1 rewrite and the post-`c49d72d` 8.4 sample:

```bash
openspec validate --strict --type change standalone-worker-kernel-reuse-v2-1
```

Result: `Change 'standalone-worker-kernel-reuse-v2-1' is valid`.

8.1 is two unaided exits: the in-process Engine suite (40 passed, `PYTEST_EXIT:0`) and the consecutive-derivative HTTP test (1 passed, `PYTEST_EXIT:0`). 8.4 acceptance samples are `verification/soak-8.4.jsonl`, written after commit `c49d72d`. 8.2, 8.3, 8.5, and 8.7 keep the records already taken on this implementation.

Numeric algorithm configuration is still future work. `docs/roadmap.md` section “明确保留的后续工作”, `docs/mathematics/operators.md` item 3, and `docs/contracts/01-planner-harness.md` and `docs/contracts/02-harness-worker.md` still say explicit working precision, tolerance, and seed are rejected until a later change defines them per operator. None of those pages mark that capability as implemented.

## Scenario evidence

Paths are under `backend/tests` unless noted. Real-kernel records are under `verification/`.

### computation-api

| Scenario | Evidence |
| --- | --- |
| Computing without a database | `api/test_compute_api.py::test_compute_api_returns_manifest_complete_math_and_health_without_database`; `verification/8.2.md` |
| No legacy or raw execution endpoint | `api/test_compute_api.py::test_requests_share_one_pool_and_the_directory_does_not_execute` |
| Repeated independent requests | same test; `verification/8.4.md` (1002 tasks, one PID) |
| Missing definition or forged verification | `compute/test_adapters.py::test_public_adapter_rejects_untrusted_or_broken_definitions`; `test_trusted_adapter_rejects_wrong_read_role_and_forged_acceptance` |
| Malformed and oversized input | `api/test_compute_api.py::test_compute_api_rejects_duplicate_json_and_explicit_memory_limit`; `test_compute_api_bounds_streamed_request_and_complete_response` |
| Unsupported numeric or memory setting | `compute/test_adapters.py::test_explicit_memory_limit_is_reported_as_unsupported_configuration`; `compute/test_numeric_policy.py::test_each_operator_declares_default_numeric_policy_and_unsupported_overrides` |
| Reconstruction binding is explicit | `compute/test_adapters.py::test_reconstruction_binding_is_required_declared_and_unique`; `compute/test_identity.py::test_reconstruction_binding_changes_record_identity` |
| Failed verification with a candidate | `api/test_compute_api.py::test_compute_api_preserves_math_block_and_rejected_candidate`; `compute/test_execute.py::test_execute_keeps_candidate_when_check_fails` |
| Preparation blocks before evaluation | `compute/test_prepare.py::test_host_static_block_has_no_executable_manifest` |
| Distinguishing three availability failures | `api/test_compute_api.py::test_compute_api_maps_stable_pool_errors`; `runtime/test_reuse_pool.py::test_queue_full_is_distinct_from_queued_waiter_timeout`; `test_exhausted_slots_fail_waiters_and_new_requests` |
| Distinguishing timeout from engine failure | `compute/test_execute.py::test_pool_faults_preserve_stable_error_codes`; `runtime/test_reuse_pool.py::test_hung_evaluation_returns_before_replacement_and_keeps_the_slot` |
| Oversized result | `api/test_compute_api.py::test_compute_api_bounds_streamed_request_and_complete_response` |
| Result survives subsequent cleanup failure | `runtime/test_reuse_pool.py::test_cleanup_failure_preserves_captured_result_and_replaces_after_exit`; `test_hung_cleanup_returns_the_result_without_waiting_for_a_new_kernel` |
| Queued client disconnects | `api/test_compute_disconnect.py::test_queued_http_disconnect_never_evaluates_or_stores_a_job` |
| Completion wins a cancellation race | `api/test_compute_disconnect.py::test_http_disconnect_after_result_capture_reuses_the_kernel`; `runtime/test_reuse_pool.py::test_result_acquired_before_cancellation_still_cleans_and_reuses` |
| Cancellation wins a completion race | `api/test_compute_disconnect.py::test_http_disconnect_during_evaluation_retires_the_kernel_once`; `runtime/test_reuse_pool.py::test_cancellation_before_result_retires_the_kernel_once` |

### computation-worker

| Scenario | Evidence |
| --- | --- |
| Executing a valid single-task computation | `compute/test_execute.py::test_execute_returns_complete_math_without_database_or_commit_claim`; `verification/8.2.md` |
| Rejecting an unregistered operator or invalid parameters | `api/test_compute_api.py::test_missing_required_operator_argument_has_structured_reason`; `ir/test_canonical_and_models.py::test_task_request_rejects_checks_and_define_function` |
| Blocking raw Wolfram code injection | `harness/test_session_harness.py::test_function_registration_extracts_symbols_and_rejects_raw_code` |
| Enforcing tensor dimensions, coordinate operations, and space/basis consistency | `ir/test_canonical_and_models.py::test_ast_keeps_exact_numbers_and_rejects_empty_tensors_and_unknown_calls` |
| Isolating symbol identities with underscore-free WL contexts | `compute/test_scoped_compiler.py::test_compiler_allocates_all_buckets_beneath_manifest_scope`; `ir/test_wxf_codec.py::test_symbol_round_trip_uses_isolated_contexts_and_preserves_exact_numbers` |
| Static pre-execution budget violation | `compute/test_budgets.py::test_limits_reject_bool_nonpositive_and_over_cap_without_rounding` |
| Runtime wall-clock or output-size budget violation | `verification/8.2.md` (`wall_time_ms` 1); `runtime/test_reuse_pool.py::test_hung_evaluation_returns_before_replacement_and_keeps_the_slot` |
| Expanding defaults without mutating canonical request identity | `compute/test_identity.py::test_request_hash_freezes_default_contract_without_generated_ids_or_memory` |
| Symbolic identity verification succeeds | `operators/test_algebra_calculus_operators.py` simplify cases; `verification/8.2.md` |
| Residual verification threshold enforcement | `runtime/test_kernel_pool.py::test_residual_above_one_millionth_is_rejected` |
| Operator configured without verification | `worker/test_programs.py::test_unconfigured_verification_is_not_run` |
| Closed-form PDE solution passes back-substitution | `operators/test_equations_linalg_operators.py::test_ode_and_pde_back_substitution` |
| PDE without closed-form symbolic solution | `operators/test_equations_linalg_operators.py::test_ode_and_pde_back_substitution` (unsolved PDE stays `no_symbolic_solution_found` and is not committed) |
| PDE missing required conditions or inputs | `operators/test_equations_linalg_operators.py::test_ode_and_pde_back_substitution` (missing conditions are `validation_failed` / `insufficient_parameters`) |
| Unmapped Wolfram object is archived with zero consumer eligibility | `harness/test_worker_sessions.py::test_unmapped_object_is_archived_as_bytes_and_cannot_be_a_premise` |
| Enforcing pre-allocation DoS limits and non-collapsing WXF checks | `ir/test_wxf_codec.py::test_depth_node_and_array_limits_fail_before_allocation`; `test_system_hold_is_accepted_and_other_holds_are_rejected` |
| Restricted algebraic simplification preserves series remainder | `worker/test_programs.py::test_program_uses_series_and_avoids_fullsimplify_and_numerical_pde` |
| Rejecting unsound downstream series operations | `worker/test_programs.py::test_integer_bounds_conflict_and_series_rules` |
| Proven empty solution set commits as valid mathematical record | `operators/test_algebra_calculus_operators.py::test_simplify_substitute_and_solve` (`empty_solution_set` is accepted) |
| Degenerate eigensystem does not expose implicit branch ordering | `ir/test_canonical_and_models.py::test_typed_payloads_cover_series_eigensystem_solutions_and_functions` (`ordering` is `unordered` with explicit multiplicity); `operators/test_equations_linalg_operators.py::test_linear_algebra_and_transforms` runs the repeated-eigenvalue matrix |
| Two-step record_hash distinguishes identical bodies | `ir/test_canonical_and_models.py::test_record_hash_tracks_validity_and_dependencies_not_acceptance` |
| Save between preparation and execution | `compute/test_execute.py::test_manifest_can_be_saved_loaded_and_executed_in_fresh_worker`; `verification/8.2.md` |
| Preparation can stop without a program | `compute/test_prepare.py::test_host_static_block_has_no_executable_manifest` |
| Unknown object remains readable after cleanup | `compute/test_execute.py::test_unknown_object_archives_only_its_own_wxf_not_the_transport_envelope`; `runtime/test_engine_cleanup.py` |
| Local symbolic check does not upgrade upstream evidence | `compute/test_acceptance.py::test_symbolic_equivalence_does_not_upgrade_numeric_upstream_claim` |
| Same Manifest on another compatible kernel | `verification/8.2.md` fresh-kernel payload match |
| Version or integrity mismatch | `compute/test_execute.py::test_replay_rejects_contract_or_environment_change_before_pool`; `test_rehashed_program_or_symbol_mapping_tamper_is_rejected_before_pool` |
| Different Manifests can have different record hashes | `compute/test_identity.py::test_manifest_hash_includes_scope_program_and_every_frozen_field` |
| Existing approximate input remains supported | `compute/test_numeric_policy.py::test_memory_budget_is_rejected_even_when_null_and_approximate_literal_is_preserved` |
| Condition queries exhaust their shared budget | `compute/test_budgets.py::test_condition_total_budget_is_spent_across_queries`; `compute/test_execute.py::test_condition_budget_block_has_no_output_and_preserves_budget_reason` |
| Short or invalid budgets | `compute/test_budgets.py::test_limits_reject_bool_nonpositive_and_over_cap_without_rounding` |
| Sequential derivative checks do not share helpers | `compute/test_live_derivative_isolation.py::test_consecutive_derivative_orders_and_assumptions_do_not_cross`; `verification/8.2.md` |
| Assumptions restore without a global reset | `compute/test_wolfram_localization.py::test_assumption_boundary_is_explicit_and_does_not_clear_global_state` |

The requirement “Atomic session commit and failure safety” has no new scenario in this delta. Its behavior is covered by `harness/test_worker_sessions.py::test_kernel_evaluation_holds_no_database_transaction` and `harness/test_session_harness.py::test_a_second_output_commit_is_rejected`.

### wolfram-kernel-pool

| Scenario | Evidence |
| --- | --- |
| Pool initializes to configured capacity | `api/test_compute_disconnect.py::test_http_serves_health_while_a_kernel_warms_and_the_request_stays_queued`; `verification/8.3.md` |
| Pool capacity changes via configuration | `runtime/test_reuse_pool.py::test_live_kernels_plus_unlanded_starts_never_exceed_capacity`; `verification/8.2.md` at n=1 |
| Exit confirmation is required before replacement | `runtime/test_reuse_pool.py::test_replacement_does_not_start_until_terminate_returns`; `verification/8.3.md` |
| Zero symbol leakage between consecutive tasks | `verification/8.2.md`; `verification/8.4.md` |
| Concurrent requests lease independent kernels | `verification/8.3.md`; `runtime/test_reuse_pool.py::test_two_ready_slots_run_on_distinct_processes_at_the_same_time` |
| Mathematical verification failure does not destroy a healthy kernel | `runtime/test_reuse_pool.py::test_math_block_and_failed_check_reuse_one_slot_without_replacement` |
| Evaluation returns structured result within limits | `runtime/test_wolfram_kernel.py::test_evaluation_wrapper_preserves_milliseconds_and_captures_value`; `verification/8.2.md` |
| Enforcing wall-clock and output-size cutoffs | `verification/8.2.md`; `runtime/test_reuse_pool.py::test_execution_deadline_uses_the_queue_clock` |
| Rejecting malformed, compressed, or raw-string evaluation requests | `compute/test_execute.py::test_execute_rejects_malformed_wxf_without_partial_math` |
| Runtime operates without host workspace mounts | `api/test_compute_api.py::test_deploy_entrypoint_is_one_worker_and_compose_has_one_service`; `verification/8.1.md` |
| Multiple web processes would multiply kernel capacity | `api/test_compute_api.py::test_extra_web_workers_do_not_create_a_pool`; `test_workers_flag_cannot_multiply_pool_capacity` |
| Pool recovers after forced kernel failure | `verification/8.3.md` (PID 34 replaced by 181 only after 34 was gone; PID 31 kept serving) |
| Recovery attempts are exhausted | `runtime/test_reuse_pool.py::test_exhausted_replenishment_stops_and_reports_unavailable`; `test_one_exhausted_slot_leaves_the_other_slot_serving` |
| Queue full and wait timeout remain distinct | `runtime/test_reuse_pool.py::test_queue_full_is_distinct_from_queued_waiter_timeout` |
| Temporary lack of ready kernels permits waiting | `runtime/test_reuse_pool.py::test_startup_with_zero_ready_queues_until_a_kernel_is_ready`; `test_busy_pool_with_zero_ready_queues_instead_of_reporting_unavailable` |
| FIFO with a cancelled waiter | `runtime/test_reuse_pool.py::test_cancelled_middle_waiter_is_removed_without_running`; `test_fifo_expiry_cancel_and_acquire_use_the_test_clock` |
| Cleanup times out after result acquisition | `runtime/test_reuse_pool.py::test_hung_cleanup_returns_the_result_without_waiting_for_a_new_kernel` |
| Exit confirmation times out | `runtime/test_reuse_pool.py::test_unconfirmed_termination_retains_capacity_and_reports_unavailable`; `verification/8.2.md` |
| Cleanup cannot corrupt a saved symbolic result | `runtime/test_engine_cleanup.py::test_engine_cleanup_removes_only_the_task_scope` |
| Unsafe or unconfirmed cleanup | `runtime/test_wolfram_kernel.py::test_cleanup_targets_each_nested_task_bucket_and_rejects_unsafe_scope`; `runtime/test_reuse_pool.py::test_cleanup_failure_preserves_captured_result_and_replaces_after_exit` |
| Late cancellation preserves reusable capacity | `runtime/test_reuse_pool.py::test_result_acquired_before_cancellation_still_cleans_and_reuses` |
| Concurrent failure notifications do not double-replace | `runtime/test_reuse_pool.py::test_overlapping_failure_signals_replenish_one_kernel` |
| Busy versus unavailable | `runtime/test_reuse_pool.py::test_busy_pool_with_zero_ready_queues_instead_of_reporting_unavailable`; `test_exhausted_slots_fail_waiters_and_new_requests` |
| Warm sequential requests reuse the same process | `verification/8.5.md`; `runtime/test_reuse_pool.py::test_capacity_one_reuses_same_process_after_verified_cleanup` |
| Sustained execution reveals resource accumulation | `verification/8.4.md` |

### session-harness

| Scenario | Evidence |
| --- | --- |
| Re-submitting an identical task returns the existing result without new attempts | `harness/test_worker_sessions.py::test_failed_task_is_not_retried_by_a_duplicate_post`; `harness/test_session_harness.py::test_retry_creates_an_attempt_only_when_requested` |
| Re-using a task_id with different request payload raises conflict | `harness/test_worker_sessions.py::test_changed_task_id_payload_conflicts_and_unaccepted_records_stay_out_of_premises` |
| Explicit retry of a transient failure reuses the fixed ExecutionManifest | `harness/test_worker_sessions.py::test_explicit_retry_reuses_the_manifest` |
| Concurrent attempts racing on the same task produce at most one commit | `harness/test_session_harness.py::test_a_second_output_commit_is_rejected` |
| Failed or crashed task leaves prior session state intact | `harness/test_worker_sessions.py::test_failed_task_is_not_retried_by_a_duplicate_post` |
| Prepare and execute do not require persistence | `compute/test_prepare.py::test_prepare_is_database_and_runtime_independent_and_freezes_full_program`; `compute/test_execute.py::test_execute_returns_complete_math_without_database_or_commit_claim` |
| Returned evidence is persisted without reclassification | `harness/test_worker_sessions.py::test_numeric_evidence_survives_a_later_symbolic_equivalence`; `test_missing_evidence_kind_is_not_stored_as_symbolic` |
| Independent service does not imply a complete session API | `api/test_compute_api.py::test_compute_api_returns_manifest_complete_math_and_health_without_database` |

### operator-registry

| Scenario | Evidence |
| --- | --- |
| Inspecting operator verification policy | `compute/test_numeric_policy.py::test_each_operator_declares_default_numeric_policy_and_unsupported_overrides` |
| Rejecting request-supplied verification overrides | `compute/test_numeric_policy.py::test_each_operator_declares_default_numeric_policy_and_unsupported_overrides` |
| Registry-driven extension without code fork | `verification/8.1.md` (13 operators still listed and executed) |
| Default derivative checking is reported accurately | `compute/test_execute.py::test_execute_preserves_actual_numeric_check_settings`; `operators/test_derivative_verification.py::test_exact_and_tolerance_evidence_are_distinct` |
| Unsupported configuration is not silently accepted | `compute/test_numeric_policy.py::test_memory_budget_is_rejected_even_when_null_and_approximate_literal_is_preserved` |
