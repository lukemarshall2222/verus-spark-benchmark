# Implementation Plan: SPARK vs Verus End-to-End Benchmark Harness

## Overview

The Harness is implemented in Python 3.12 (DD1) as the package `harness` in a `src/` layout, with Hypothesis for property tests (DD2), Podman for containers (DD3), one Git repository holding `corpus/` and `config/` (DD4), a single-writer Results_Store service over SQLite (DD5), a content-addressed Artifact_Archive (DD6), SHA-256 and UUIDv7 (DD7), RFC 8785 canonical JSON with integer times and decimal-string statistics (DD9), and in-image Libadalang and `verus_syn` parser helpers (DD10).

The plan builds bottom-up so that each step uses pieces that are already tested:

1. Scaffolding, Git helpers, and the schemas for Task definitions and the Harness_Configuration.
2. Pure core logic: canonical encoding; record schemas and the Results_Store service; the Artifact_Archive; the Corpus loader and validator; the Metric_Collector algorithms; Manual_Records and enrollment; the Protocol_Gate.
3. Tool side: parser-helper code and Containerfile/pinning-script definitions; Tool output parsers, `collect_metrics`, and re-derivation; Tool adapters; the Runner with containers and network isolation; CPU time accounting.
4. Development-profile integration fixtures and parser checks remain unscored; Task 24 then adds the scored Apple Silicon controller plus Podman/libkrun native Linux ARM64 Hardware_Class, approves its hardware manifest, builds scored `linux/arm64` image closures, and runs final Tool Adapter confirmations on that class.
5. The Scheduler, mutation engine, Change-Request applier, performance harness, Reproducer, Report_Generator (with the R/lme4 bridge), exports, and the Participant_Environment proxy.
6. Wiring in a composition root and event layer, then a scripted mini-pilot over the fixture Tasks.

Conventions used by every task:

- Rules, mappings, settings, and confirmations are read from the Corpus/Harness_Configuration commit recorded for the run, never from the working tree.
- No binary float appears in any record: times are integer milliseconds (microseconds where marked) and statistics are decimal strings.
- Property tests live in `tests/property/test_pNN_<name>.py`, run at least 100 Hypothesis examples, and carry the comment `# Feature: spark-verus-e2e-benchmark, Property N: <title>`.
- Tests that need external resources use pytest markers: `container` (pinned images), `hardware_class` (a host of the declared Hardware_Class), `libadalang`, `verus_helper`, `r_image`.

Out of scope for this coding plan: real human participants, recruitment, consent and ethics approval, delivery of training, the real pilot study and main study, and the publication deposit itself. The final task runs a scripted mini-pilot with simulated participants over fixture Tasks instead.

## Tasks

- [x] 1. Set up the project, repository layout, and configuration schemas
  - [x] 1.1 Create the Python package and tooling
    - Write `pyproject.toml` for Python 3.12 with the `src/harness/` package; runtime dependencies `rfc8785`, `zstandard`, `cryptography`, `jsonschema`, `numpy`, `scipy`, `statsmodels`; dev dependencies `pytest`, `hypothesis`, `ruff`, `mypy` (strict); console script `harness = harness.cli:main` (filled in by task 38.3)
    - Configure ruff and mypy in `pyproject.toml`; add `tests/conftest.py` with Hypothesis profiles `default` (`max_examples=100`) and `ci` (more examples, used for the store and gate state machines), and the markers `container`, `hardware_class`, `libadalang`, `verus_helper`, `r_image`, each skipped unless its environment variable enables it
    - Add `src/harness/version.py::harness_version()` that returns the commit hash of the Harness code
    - _Requirements: 16.5_

  - [x] 1.2 Add Git helpers and the `corpus/` and `config/` layout (DD4)
    - `src/harness/gitrepo.py`: `read_file(commit, path)` and `read_tree(commit, directory)` that read from a commit and never from the working tree; `tree_hash(commit, directory)`; `uncommitted_changes(directory)`; `create_signed_tag` and `verify_tag`
    - Create `corpus/tasks/`, `corpus/baselines/`, `corpus/change_requests/`, `corpus/shared/`, and `config/` following the design's Corpus layout, each with a placeholder file
    - _Requirements: 1.27, 16.4, 16.6_

  - [x] 1.3 Define the Task definition schema
    - `src/harness/schemas/task_definition.schema.json` and frozen dataclasses in `src/harness/corpus/model.py` for `task.toml`: Task identifier, Track, Property_Levels, Integer_Semantics, Track 5 and Track 6 selection, source collection, original Tool, port, source item identifier, URL and commit, topics covered, frame-condition opt-in, Track 4 source URL, licence, and basis of realism
    - Schemas for the per-Task files: `prover_settings/<tool>/<condition>.toml`, `build_files/`, `test_drivers/` with content hashes, `test_vectors/*.io`, `performance_inputs/*.perf` (size label, expected output checksum, inner loop count, per-repetition time limit), the per-Test_Vector time limit, `stress_tests/*.toml` (invariants, schedule count), `in_source_limit_caps.toml`, `escape_hatch_policy.toml` (forbid-all, or permitted kinds with an optional maximum), Track 4 `starting_code/`, the Unverified_Baseline revision, and the per-Track split into two matched Task sets
    - Schema for `corpus/change_requests/<task_id>/<nnn>/`: identifier, position, Tool-independent description, changes-Neutral-Specification flag, per-Tool patch, changed specification parts, added Test_Vectors, Reference_Repaired_Version per Tool
    - _Requirements: 1.1, 1.2, 1.3, 1.4, 1.5, 1.6, 1.7, 1.8, 1.9, 1.10, 2.1, 2.2, 2.3, 2.4, 2.5, 2.6, 2.7, 3.1, 3.13, 3.16, 15.17, 25.3, 30.1, 30.2, 30.3_

  - [x] 1.4 Define the Harness_Configuration schema, the confirmations block, and the pre-registered analysis plan
    - `src/harness/schemas/harness_configuration.schema.json`, `confirmations.schema.json`, `analysis_plan.schema.json`, `prover_settings/spark.schema.json`, `prover_settings/verus.schema.json`, `manual_record_fields.schema.json`; typed model `src/harness/config/model.py`; `src/harness/config/loader.py::load_config(repo, commit) -> Config`
    - Cover every key in the design's Harness_Configuration section, including image digests (Tool, alternate-Solver, baseline, R + lme4), the single Hardware_Class, the Verification_Run core count, the single performance core and the Track 7 core set, Solver sets per Tool and Condition, all versioned maps and lists, run-level and invocation limits, Study_Phase declarations per Participant and per period, the counterbalancing scheme, training budget and tolerance, time budgets, idle-gap threshold, mutation and seed counts, alternate Solver versions, compiler flags per build, interleaving scheme and seed, N and warm-up counts, tolerances, minimum repetition duration, retention period, query-archiving scope, call-graph extraction version, exit-status maps, expected and required Raw_Artifact kinds, reviewer counts, chain-verification interval, the deferred Test_Vector timeout, decimal precision, and the reproduction match-rate threshold
    - Store the confirmations block as one file per item, `config/confirmations/<item>.toml` for `gnatprove_invocation`, `verus_invocation`, and `A` to `P`; each holds `status` (`unconfirmed` or `confirmed`), Tool version, image digest, evidence artifact hashes, and the item's values; `Config.confirmation(item)` raises `UnconfirmedError` when a required item is unconfirmed
    - Analysis plan per metric: primary model (lme4 `lmer` or `glmer` with crossed random intercepts for Participant and Task, Tool fixed), whether the sample allows it, the secondary paired test, the McNemar binary, the Wilcoxon per-Task aggregation, the effect-size estimator, the bootstrap level and resample count, and the Holm family
    - _Requirements: 1.10, 1.11, 1.25, 5.1, 5.2, 5.3, 5.4, 5.7, 5.8, 5.12, 6.7, 7.1, 8.4, 8.7, 8.15, 8.16, 9.4, 12.1, 14.2, 15.12, 15.14, 17.10, 17.13, 18.2, 18.7, 19.9, 20.1, 25.6, 26.12, 27.9, 27.10, 32.6, 32.7, 32.10, 33.9, 34.13, 35.1, 35.3, 35.10, 37.18, 37.19, 37.20, 37.21, 37.22, 39.8, 39.11_

  - [x] 1.5 Write the provisional default configuration
    - Create the default `config/` tree; tag every value that a Decision marks provisional with `provisional = true`
    - Default Escape_Hatch_Lists with the SPARK kinds of Requirement 15 criterion 19 (including `SPARK_Mode => Off` and `pragma SPARK_Mode (Off)` as one span kind, and unanalyzed unit) and the Verus kinds of criterion 20 (including code outside `verus!`); the criterion 21 candidates listed as `candidate` until experiment J
    - Default annotation-line categories (specification, flow contract, proof annotation, trusted escape hatch), the default SPARK Runtime_Check_Goal rule (the runtime checks Goal_Category), the default expected Raw_Artifact kinds, N = 30 and 5 warm-up launches, mutation counts, and the capacity-model terms (`c`, `t_v`, `t_z`, `t_tv`, per-launch time, discard rates, `R`)
    - Pre-fill each confirmations file with the documentation answer recorded in the design's Tool Adapters section and `status = "unconfirmed"`
    - _Requirements: 15.19, 15.20, 18.3, 18.8, 35.1_

  - [x] 1.6 Write unit tests for schemas and configuration loading
    - The default tree validates; `load_config` reads from the commit and ignores working-tree edits; `Config.confirmation` raises for an unconfirmed required item; a Prover_Settings file missing a schema-listed key fails validation
    - _Requirements: 1.11, 16.6_

- [x] 2. Implement canonical encoding and identifiers (DD7, DD9)
  - [x] 2.1 Implement canonical JSON, hashing, and identifiers
    - `src/harness/canonical.py`: `encode(obj) -> bytes` with RFC 8785 JCS through `rfc8785`; reject any `float` anywhere in the value with an error naming its path; `Millis` and `Micros` integer types; `decimal_str(value, precision)` using `decimal.Decimal` with ROUND_HALF_EVEN at the configured precision; sentinels `NOT_APPLICABLE` and `NOT_AVAILABLE` that serialize distinctly from an absent field; `decode(bytes)` that preserves integer versus string
    - `src/harness/hashing.py`: `sha256_hex(data)` and `record_hash(content_bytes, prev_hash)`; `src/harness/ids.py`: UUIDv7 generation
    - _Requirements: 8.2, 13.7, 34.12, 36.12, 40.5_

  - [x] 2.2 Write unit tests for canonical encoding
    - Float rejection with path, key-order insensitivity of the encoded bytes, decimal rounding at the declared precision, sentinel versus absent, UUIDv7 time ordering
    - _Requirements: 13.7, 36.12_

- [x] 3. Implement record schemas and the Results_Store service (DD5)
  - [x] 3.1 Define every record type
    - `src/harness/records/` with one frozen dataclass and one JSON Schema per record type in the design's Data Models: Run_Record with the `run_kind` discriminator and per-kind fields recorded `not applicable`, ProofGoalRecord, Occurrence, Invocation_Record, EnrollmentRecord, TaskStartEvent, WorkPeriodEnd, RefusalEntry, ChangeRequestApplication, JobEvent, ExpressibilityJudgment, EquivalenceSignOff, ParticipantRecord, GateDecision, ProtocolDeviation, DerivedMetricRecord, StabilityDerivedRecord, RepairMetricRecord, EffortProxyRecord, CorrectionRecord, SupersessionRecord, ReEvaluationRecord, ComparisonRecord, AuditRecord, MutationNotRunRecord, ApprovedConfigurationLogEntry, SignedChainHead, ReferenceSolutionVersion
    - Every record carries `record_id`, `record_type`, `created_at`, `record_hash`, `prev_hash`; Participants appear only as anonymized IDs; each schema carries a schema version
    - _Requirements: 8.2, 9.8, 13.9, 19.14, 25.2, 34.1, 36.7_

  - [x] 3.2 Implement the SQLite storage engine
    - `src/harness/store/db.py`: WAL mode; `records` table (sequence number, `record_id` primary key, type, `created_at`, JCS content bytes, `record_hash`, `prev_hash`) with triggers that abort UPDATE and DELETE; `artifact_entries` table; the mutable `job_queue` table; indexes for references to Run_Records; a storage interface that a PostgreSQL engine can implement later
    - _Requirements: 34.1, 34.2, 34.15_

  - [x] 3.3 Implement the hash chain and signed chain-head checkpoints
    - `src/harness/store/chain.py`: `record_hash = SHA-256(JCS(content) ‖ prev_hash)` at append; `verify_chain() -> IntegrityReport` that names the first record whose stored hash differs from the recomputed hash; `checkpoint()` signs the head hash with the researcher-held Ed25519 key (`cryptography`), appends a SignedChainHead, and creates a signed tag `chain-head/<seq>`; `verify_against_checkpoints()` detects a moved head after wholesale rechaining
    - _Requirements: 34.12, 34.13, 34.14_

  - [x] 3.4 Implement the single-writer service, authentication, and capabilities
    - `src/harness/store/service.py` (the only process that opens the database), `auth.py` (per-component and per-person signed tokens, mutual TLS), `server.py`, `client.py::StoreClient`
    - Capability table from principal to the record types it may append; the Participant_Environment principal may append only invocation, commit-receipt, Task_Start_Event, and Work_Period-end records
    - `append`, `get`, `query`, and a `subscribe` notification stream; modify or delete requests are rejected with an error and an AuditRecord holding the authenticated requester; a second Run_Record with an existing Run_Record identifier is rejected and audited
    - _Requirements: 9.8, 19.14, 34.1, 34.2, 34.3, 34.11_

  - [x] 3.5 Implement corrections and correction chains
    - `ResultsStoreService.correct(steward_auth, target_id, content, reason)`: Data_Steward role required (others rejected and audited); missing target, content, or reason rejected with each field named; a target already superseded is rejected with the latest correction identifier; an appended correction is audited
    - `get(record_id)` returns the record with every correction identifier of its chain; `current_content(record_id)` returns the latest correction's content
    - _Requirements: 34.4, 34.5, 34.6, 34.7, 34.8, 34.9, 34.10_

  - [x] 3.6 Implement the Refusal_Log, JobEvents, and the live job queue
    - `src/harness/store/queue.py`: `append_refusal(entry)`; queue-row create and state update allowed only for the Scheduler principal, each in the same transaction as one appended JobEvent; on service start, check every job's queue state against its newest JobEvent and report mismatches
    - _Requirements: 8.14, 9.7_

  - [x] 3.7 Write property test for append-only, read-stable storage
    - **Property 9: Results_Store is append-only and read-stable**
    - **Validates: Requirements 34.2, 34.11, 34.15**
    - `tests/property/test_p09_store_append_only.py`: `RuleBasedStateMachine` with rules append, modify attempt, delete attempt, duplicate Run_Record, read, and service restart; invariant that every read equals the written field values

  - [x] 3.8 Write property test for hash chain and chain-head tamper detection
    - **Property 10: Record hash chain and chain-head anchoring detect tampering**
    - **Validates: Requirements 34.12, 34.13, 34.14**
    - `tests/property/test_p10_hash_chain.py`: generated append sequences verify; a single tampered record is reported as the first bad record; a rechained store is caught by the signed checkpoint

  - [x] 3.9 Write unit tests for the store service
    - Capability rejections per principal, every correction rule, the Audit_Log content, duplicate Run_Record rejection, the job-queue restart check
    - _Requirements: 34.3, 34.4, 34.5, 34.6, 34.7, 34.8, 34.11_

- [x] 4. Implement the Artifact_Archive (DD6)
  - [x] 4.1 Implement the content-addressed archive
    - `src/harness/archive/blobstore.py` and `archive.py`: `store(run_id, kind, data) -> ArtifactEntry` writes `archive/<hash[:2]>/<hash>` only when the content is new, zstd-compresses SMT-LIB kinds (hash over the uncompressed content), and appends one entry linked to exactly one Run_Record through the store service
    - `fetch(run_id)` returns every entry with kind and content hash; `verify(entry)` re-hashes on retrieval and raises `IntegrityError` naming the artifact and its Run_Record without returning the content; `missing_expected_kinds(tool, run_kind, stored)` checks against the configured expected kinds; no deletion path exists before the retention end
    - _Requirements: 35.1, 35.2, 35.5, 35.6, 35.7, 35.8, 35.9, 35.10, 35.12, 35.13, 35.14_

  - [x] 4.2 Implement the publication package
    - `src/harness/archive/package.py::build_package(out_dir)`: deterministic manifest (artifact kind, content hash, Run_Record identifier) plus blobs plus the signed chain-head checkpoints, packed as a reproducible tar for deposit
    - _Requirements: 35.11_

  - [x] 4.3 Write property test for artifact round trip and deduplication
    - **Property 11: Artifact content-hash round trip and deduplication**
    - **Validates: Requirements 35.6, 35.9, 35.12, 35.13**
    - `tests/property/test_p11_archive.py`: random byte contents and kinds; recomputed hash equals recorded hash; tampered blobs raise `IntegrityError`; identical contents are stored once

  - [x] 4.4 Write unit tests for the archive
    - Compression only for SMT-LIB kinds, missing expected kinds, publication manifest content and byte-identical rebuild
    - _Requirements: 35.7, 35.8, 35.11_

- [x] 5. Checkpoint - Ensure all tests pass
  - Ensure all tests pass, ask the user if questions arise.

- [x] 6. Implement the Corpus loader, validator, specification hashing core, and Approved_Configuration_Log
  - [x] 6.1 Implement the specification hashing core and parser protocols
    - `src/harness/spec/elements.py`: `SpecElement(qualified_name, kind, tokens, span)`, `element_hash(tokens)` as SHA-256 over the canonical serialization of the token sequence, `specification_hash(elements)` over the sorted `(qualified_name, kind, element_hash)` entries, `neutral_spec_hash(files)` as a plain content hash
    - `src/harness/parsers/protocols.py`: protocols `SpecElementExtractor`, `Formatter`, `UnitLister`, `CallGraphExtractor`, `TokenScanner`, `ConstructSpans`, `Resolver`, and `ParseError(file, message)`; `src/harness/schemas/helper_output.schema.json` for the JSON the parser helpers of task 16 emit
    - _Requirements: 1.16, 1.17, 1.26, 1.29, 21.2_

  - [x] 6.2 Implement the Corpus loader
    - `src/harness/corpus/loader.py::load_corpus(repo, commit) -> Corpus`; accepted Task versions are tags `task/<id>/v<n>` with an acceptance manifest; the current version is the most recently accepted one; every accepted version stays retrievable by Task identifier and version; the Neutral_Specification and each Translation are retrievable as separate parts
    - _Requirements: 1.8, 1.15, 1.27, 1.28_

  - [x] 6.3 Implement the Applicable_Expressibility_Judgment view
    - `src/harness/corpus/judgments.py::applicable_judgment(task, tool, store)`: the most recently stored judgment with two agreeing reviewers, at least one from the judged Tool's community, naming the current Neutral_Specification hash; otherwise "not judged"; Track 7 Tasks require a judgment for both Tools
    - _Requirements: 4.5, 4.6, 4.7_

  - [x] 6.4 Implement Task definition validation
    - `src/harness/corpus/validate.py::validate_task(defn, ctx) -> list[FieldError]` covering: required fields and empty values; allowed values and duplicate Task identifiers; absent Translations versus not-expressible judgments; I/O format of Test_Vectors; floating-point types from the per-language list; Prover_Settings completeness against the schema
    - Build_File rules: SPARK `gnat.adc` applies `pragma SPARK_Mode (On)` as `Global_Configuration_Pragmas` referenced by the `.gpr`; Cargo builds use a `.cargo/config.toml` source replacement over vendored crates; every dependency is in the pinned image or `vendor/`
    - Track and provenance rules, Property_Level rules per Track, Track 4 Starting_Code and realism fields, Track 7 single-threaded Test_Vector scenarios and Stress_Tests, three-size Performance_Inputs when size-dependent, Escape_Hatch_Policy kinds against the Escape_Hatch_List, Track 5/6 selection versus expressibility
    - _Requirements: 1.2, 1.4, 1.5, 1.6, 1.11, 1.12, 1.13, 1.14, 1.19, 1.20, 1.21, 1.22, 1.23, 1.24, 1.25, 2.8, 2.9, 2.10, 2.11, 2.12, 3.3, 3.6, 3.7, 3.9, 3.10, 3.15, 3.17, 3.18, 3.19, 15.18_

  - [x] 6.5 Implement Corpus acceptance
    - `src/harness/corpus/accept.py::accept_task(repo, candidate_commit, extractor, formatter) -> Accepted | Rejected`: validate; extract Specification_Elements of each Translation through the injected `SpecElementExtractor` and reject with element, file, and parser or extraction error on `ParseError`, including an `incomplete_semantics` error raised when a helper cannot emit the complete semantics-bearing stream; record Element_Hashes, each Translation's Specification_Hash, and the Neutral_Specification hash; compute Track 4 KLOC in `src/harness/corpus/kloc.py` from the formatted Starting_Code through the injected `Formatter` and warn outside 1–3 KLOC; record "no new Equivalence_Sign_Off needed" when hashes, Integer_Semantics, and Property_Levels are unchanged
    - Rejection is atomic: validation runs on the candidate commit, and the tag and manifest are written only on success, so a rejected Task leaves the Corpus unchanged and every failing field or file is reported
    - `corpus_topic_report(corpus)` checks per-topic target counts for each Track
    - _Requirements: 1.15, 1.16, 1.17, 1.18, 1.26, 1.29, 3.2, 3.4, 3.5, 3.8, 3.11, 3.12, 3.14, 3.18_

  - [x] 6.6 Implement the Approved_Configuration_Log
    - `src/harness/config/approval.py::approve(repo, commit, directory)`: entries keyed on (repository commit, directory, directory tree hash) so `corpus/` and `config/` are approved independently; appends ApprovedConfigurationLogEntry with `current_from` and closes the previous entry's `current_to`; signed tag
    - Block a config approval that omits a default Escape_Hatch_List entry, that changes an Escape_Hatch_List or pins a new Tool version without a recorded review by one reviewer per Tool_Community, or that has a required confirmation unconfirmed; assign a new Escape_Hatch_List version identifier on change; `current_at(directory, time)` lookup
    - _Requirements: 15.22, 15.23, 15.24, 23.8_

  - [x] 6.7 Write property test for Corpus rejection
    - **Property 27: Corpus rejection leaves the Corpus unchanged**
    - **Validates: Requirements 1.20, 1.23, 1.26, 2.8, 3.17**
    - `tests/property/test_p27_corpus_rejection.py`: generate valid Task definitions, inject a missing field, a disallowed value, or a fake extractor `ParseError`; assert the repo refs and manifests are unchanged and every failing field or file is reported

  - [x] 6.8 Write unit tests for validation and approval
    - One example per rejection rule of Requirements 1 to 3 and 15.18 with its reported fields; the Track 4 KLOC warning; approval blocking for a missing default entry, a missing review, and an unconfirmed item
    - _Requirements: 1.21, 1.22, 1.24, 1.25, 2.9, 2.10, 2.11, 2.12, 3.12, 3.18, 3.19, 15.18, 15.22, 15.23_

- [x] 7. Implement Metric_Collector goal outcomes, categories, Task_Outcome, times, and environment capture
  - [x] 7.1 Implement goal-status mapping and Proof_Goal identity
    - `src/harness/metrics/goals.py::map_goals(reported, goal_status_map) -> GoalResults`: one Goal_Outcome per goal whose Tool status the map covers; an uncovered status keeps the Tool status, is marked unmapped, and sets outcome-incomplete; records the mapping version
    - Per goal: file, line, enclosing unit, check kind, and `position_ordinal` (1-based rank among goals of the same check kind in the same unit, in source order); each missing item recorded and a dependent position `not available`; `goal_identity()` is `(tool, file, enclosing_unit, check_kind, position_ordinal)` without the line
    - Counts per outcome, unmapped count, and total, with `total == sum(outcome counts) + unmapped` asserted
    - _Requirements: 11.1, 11.2, 11.3, 11.4, 11.5, 11.6, 11.7, 11.13, 11.14_

  - [x] 7.2 Write property test for the goal-count sum
    - **Property 1: Goal-count sum invariant**
    - **Validates: Requirements 11.13, 11.14**
    - `tests/property/test_p01_goal_counts.py`: generated goal lists with random Tool statuses and random mapping coverage

  - [x] 7.3 Implement per-goal Goal_Category
    - `src/harness/metrics/categories.py::categorize(goals, check_kind_map, category_config)`: category from each goal's own check kind through the configured check-kind→Goal_Category map; no category → `not available`; an unmapped check kind sets outcome-incomplete and reports the label; zero-filled counts per (category, outcome); `cross_check(summary_totals, counts)` against the `gnatprove.out` table; data and flow dependencies as one or two categories per confirmation F; Verus per-function name, verified count, and error count; no goal results → counts `not available`; records the category configuration version
    - _Requirements: 12.1, 12.2, 12.3, 12.4, 12.5, 12.6, 12.7, 12.8, 12.9, 12.10, 12.11_

  - [x] 7.4 Write property test for category marginals
    - **Property 2: Category-count marginal invariant**
    - **Validates: Requirements 12.3, 12.9**
    - `tests/property/test_p02_category_marginals.py`

  - [x] 7.5 Implement Task_Outcome and within-Tool unit counts
    - `src/harness/metrics/outcome.py::task_outcome(run)` as the total decision function of the design (unset, not verified, fully verified with zero-goal flag, partially verified)
    - `within_tool_units(goals, tool, confirmations)`: SPARK subprograms with at least one goal and those fully proved; Verus fully proved functions when confirmation E allows it
    - _Requirements: 11.15, 11.16, 11.17, 11.18, 11.19, 11.20, 11.21_

  - [x] 7.6 Write property test for Task_Outcome totality
    - **Property 8: Task_Outcome derivation is total and single-valued**
    - **Validates: Requirements 11.15, 11.16, 11.17, 11.18, 11.19**
    - `tests/property/test_p08_task_outcome.py`: all combinations of outcome-incomplete, goal-results state, termination cause, and all-proved, checked against an independent decision table

  - [x] 7.7 Implement time metrics from archived raw timing files
    - `src/harness/metrics/times.py::derive_times(timing_file, run_kind, confirmations) -> Times`: wall-clock from Tool start to exit (first to last Solver process for a Query_Mutation run); container start-up separately; total CPU from cgroup `usage_usec` before and after; per-Solver CPU from the per-executable accumulator output; Tool-reported per-Solver times labelled separately; cores; values measured up to the stop for limit or abnormal ends; integer milliseconds
    - Solver CPU that cannot be attributed is `not available` and marks only that field timing-incomplete; Verus Solver CPU only where confirmation G records a separate Z3 process; raise `InvariantViolation` if Solver CPU exceeds total CPU
    - _Requirements: 13.1, 13.2, 13.3, 13.4, 13.5, 13.6, 13.7, 13.8, 13.10, 13.11, 13.12, 29.2, 29.3, 40.1_

  - [x] 7.8 Write property test for Solver time bound
    - **Property 3: Solver time is bounded by total time**
    - **Validates: Requirements 13.5, 13.6, 13.12**
    - `tests/property/test_p03_solver_time.py`: generated per-process CPU samples inside one cgroup

  - [x] 7.9 Implement environment capture and Incompleteness_Markers
    - `src/harness/metrics/markers.py`: the `Markers` type for outcome, timing, line-count, escape-hatch, environment, and artifact (with kinds) markers and their details
    - `src/harness/metrics/environment.py::environment_fields(observed, run)`: Tool version (`not applicable` for baselines), compiler versions, image digest, Hardware_ID, Solver versions of the run's Solver set or the substituted alternates, both Z3 versions and the one used for Z3_Only runs, repository commit with Corpus and config tree hashes, Harness version; a missing field or a tree hash that changed by the end of the run marks environment-incomplete with the fields or directories listed
    - _Requirements: 16.1, 16.2, 16.3, 16.4, 16.5, 16.8, 16.9, 16.10_

  - [x] 7.10 Write unit tests for goals, categories, and environment
    - Zero-goal fully verified run, partial goal results, no-results category counts, an unrecognized category label, the summary-table cross-check, both Z3 versions on a Z3_Only run, a tree hash changed mid-run
    - _Requirements: 11.17, 11.19, 12.10, 12.11, 16.3, 16.10_

- [x] 8. Implement Metric_Collector line classification, Escape_Hatch scanning, and the analysis-coverage check
  - [x] 8.1 Implement line classification with precedence
    - `src/harness/metrics/lines.py::classify_lines(formatted_files, construct_spans, escape_spans, rules) -> LineCounts | NotAvailable`: counted files are Solution sources plus Corpus-provided specification files, never Test_Drivers, Build_Files, or generated files; input text is already formatted by the injected `Formatter`; blank and comment-only lines dropped; categories from the rules applied to construct spans that the parser helper reports for the formatted text; precedence trusted escape hatch, proof annotation, specification, flow contract, executable; escape-span lines are trusted; In_Source_Limits are proof annotation
    - Token counts per category; added lines per category from the formatted diff Starting_Code→Solution_Version; missing rules or an unclassifiable line give `not available` with line-count-incomplete and the file and line; rules version recorded; counts recorded even when the run failed or did not compile
    - _Requirements: 14.1, 14.2, 14.3, 14.4, 14.5, 14.6, 14.7, 14.8, 14.9, 14.10, 14.11, 14.12, 14.13, 14.14, 14.15, 14.16_

  - [x] 8.2 Write property test for line-count sum and single assignment
    - **Property 4: Line-count sum invariant and single assignment**
    - **Validates: Requirements 14.7, 14.8, 14.13**
    - `tests/property/test_p04_line_counts.py`: generated lines with random construct sets and spans

  - [x] 8.3 Write property test for escape-hatch lines
    - **Property 5: Escape-hatch lines are trusted lines**
    - **Validates: Requirements 14.9, 14.16**
    - `tests/property/test_p05_escape_lines.py`

  - [x] 8.4 Implement Escape_Hatch and In_Source_Limit scanning
    - `src/harness/metrics/escape.py::scan_escape_hatches(token_streams, item_spans, escape_list) -> EscapeInventory`: matches over parser tokens so comments and string literals are excluded; every Solution source file including Corpus-provided ones and no Tool-shipped library file; `SPARK_Mode => Off` and `pragma SPARK_Mode (Off)` as one kind with the first and last line of the excluded region in each file; `external_body`/`external` with the marked item's first and last lines; enclosing unit per occurrence; counts per kind, zero included
    - `scan_in_source_limits(token_streams, kinds, caps)`: kind, value, file, line, exceeds-cap flag; an unreadable list or unscannable file marks escape-hatch-incomplete and lists each one; list version recorded
    - _Requirements: 15.1, 15.2, 15.3, 15.4, 15.5, 15.6, 15.12, 15.13, 15.14, 15.15, 15.16_

  - [x] 8.5 Implement the analysis-coverage check
    - `src/harness/metrics/coverage.py::coverage_check(run, units, analyzed, escape_spans)` per the design pseudocode: not performed (with termination cause) unless completed with goal results; executable units from the injected `UnitLister` (SPARK subprogram bodies incl. ghost and expression functions; Verus non-spec, non-proof functions with bodies incl. items outside `verus!`); units inside an escape span skipped; a unit in a compilation unit marked incomplete because of errors is not covered; unknown status marks escape-hatch-incomplete; a unit analyzed with zero goals is covered; each uncovered unit is an unanalyzed-unit or code-outside-`verus!` occurrence with file, first line, span, and enclosing unit
    - _Requirements: 15.7, 15.8, 15.9, 15.10, 15.11, 15.26_

  - [x] 8.6 Write property test for coverage versus escape spans
    - **Property 35: Coverage check never reports a unit inside an Escape_Hatch span**
    - **Validates: Requirements 15.7**
    - `tests/property/test_p35_coverage_spans.py`: generated unit spans, escape spans, and analyzed sets

  - [x] 8.7 Write unit tests for scanning and coverage
    - `SPARK_Mode => Off` regions over several files, a construct inside a comment or string is ignored, an unreadable list, a coverage check that is not performed, an incomplete compilation unit
    - _Requirements: 15.1, 15.5, 15.10, 15.11, 15.16_

- [x] 9. Implement Metric_Collector Entry_Point attribution and Change_Request goal matching
  - [x] 9.1 Implement the call graph and Entry_Point results
    - `src/harness/metrics/callgraph.py`: `CallGraph` with one node per Solution subprogram or function and edges for calls and lemma uses anywhere in declarations, contracts, bodies, ghost code, and `by`/proof blocks; `add_implicit_nodes` adds `P'Elab_Spec` and `P'Elab_Body` per package (edges to what elaboration calls; incoming edges only from an enclosing subprogram or elaboration node) and a Verus module-level node only when confirmation E enables it; implicit nodes never count as within-Tool units
    - `src/harness/metrics/entry_points.py::entry_point_results(run, goals, graph, entry_points, cfg)`: goal→node attribution (package goals to the spec or body elaboration node by file); `not available` with each reason for no results, extraction failure, an unmapped goal, or an unattributable goal; an Entry_Point absent from the graph is not fully proved; an empty reachable goal set is fully proved; records declared count, fully proved count, per-entry results, and the call-graph extraction version
    - _Requirements: 11.22, 11.23, 11.24, 11.27_

  - [x] 9.2 Write property test for Entry_Point monotonicity
    - **Property 34: Entry_Point fully-proved is monotone in proved goals**
    - **Validates: Requirements 11.27**
    - `tests/property/test_p34_entry_point_monotone.py`: random DAGs and cyclic graphs, random goal attributions, flip goals to proved one at a time

  - [x] 9.3 Implement patch line mapping and cross-Change_Request matching
    - `src/harness/metrics/patch.py::parse_patch(unified_diff) -> LineMap` with file renames and deletions, unchanged line→line′, and changed hunks
    - `src/harness/metrics/cr_matching.py::match_across_cr(pre, post, patch)` per the design: outside changed hunks by (tool, mapped file, enclosing unit, check kind, mapped line) paired in position order; inside changed hunks by hunk ordinal of the same check kind per side; unmatched pre-change goals removed (including goals with a missing file, line, unit, or kind), unmatched post-change goals added
    - _Requirements: 11.9, 11.10, 11.11, 11.12_

  - [x] 9.4 Write property test for one-to-one matching
    - **Property 30: Change-Request goal matching is one-to-one**
    - **Validates: Requirements 11.9, 11.10, 11.11, 11.12**
    - `tests/property/test_p30_cr_matching.py`: generated patches with insertions, deletions, and replacements, and goal sets on both sides

  - [x] 9.5 Implement Broken_Goal classification
    - `src/harness/metrics/broken_goals.py`: `pre_change_run(cr, solution, runs, gate_view)` selects the earliest-start Primary_Condition Verification_Run on the applied-to version that is fully verified and Eligible when the Pre_Repair_Verification_Run ends, else the earliest completed-with-results run that is not outcome-incomplete; `broken_goals(cr, solution)` returns broke and added (from the Pre_Repair run) and removed (from the pre-change run) with counts including zero, or `not available` with the reason
    - _Requirements: 31.2, 31.3, 31.11, 31.14_

  - [x] 9.6 Write property test for Broken_Goal partition
    - **Property 29: Broken_Goal kinds partition the matched and unmatched goals**
    - **Validates: Requirements 31.3, 11.12**
    - `tests/property/test_p29_broken_goals.py`

- [x] 10. Implement Metric_Collector Test_Vector outcomes, Effort_Proxies, and Track 4 metrics
  - [x] 10.1 Implement Test_Vector and Stress_Test outcome derivation
    - `src/harness/metrics/test_vectors.py::derive_outcomes(outputs, required_vectors, stress_tests)`: exactly one outcome per required Test_Vector; pass when the observed output in the I/O format is identical to the expected output; Stress_Test pass when every invariant held in every schedule, else fail with each failing seed and violated invariant; runtime error, panic, crash, or per-vector timeout is fail with the termination cause; compile failure records every vector and Stress_Test as not run with the reason and a reference to the archived compiler output; differing outcomes for the same vector and Solution_Version give fail plus the flaky mark; compiler version, flags, and Test_Driver hash recorded
    - _Requirements: 10.8, 10.10, 10.11, 10.12, 10.13, 10.14, 10.15_

  - [x] 10.2 Implement Effort_Proxy derivation from records only
    - `src/harness/metrics/effort.py::derive_effort(participant, task, tool, property_level, records) -> EffortProxyRecord` per the design pseudocode, reading only Task_Start_Events, Invocation_Records, commit receipts, the Verification_Runs on those commits, and their newest Gate_Decisions
    - Only Invocation_Records count as invocations; first fully verified commit; invocations up to its commit time; iterations as checked-source-hash changes with the first invocation counted; calendar time; active time with gaps above the idle-gap threshold removed; post-verification invocations; not-reached values with all invocations and elapsed time; zero invocations; Work_Period end time and cause; Track 3 Functional_Correctness measured from the AoRTE first fully verified commit; commit receipt time and VCS timestamp; Metric_Collector version
    - _Requirements: 17.1, 17.2, 17.3, 17.4, 17.5, 17.6, 17.7, 17.8, 17.9, 17.10, 17.11, 17.12, 17.13, 17.14, 17.15, 17.16, 40.2, 40.3_

  - [x] 10.3 Write property test for Effort_Proxy re-derivation
    - **Property 22: Effort_Proxy re-derivation from records only**
    - **Validates: Requirements 17.1, 40.2**
    - `tests/property/test_p22_effort_rederive.py`: generated record histories; re-derivation with the Tool adapters replaced by a sentinel that fails on any call

  - [x] 10.4 Write property test for iteration counting
    - **Property 23: Iteration count equals source-change count**
    - **Validates: Requirements 17.7, 17.8**
    - `tests/property/test_p23_iterations.py`

  - [x] 10.5 Write property test for active versus calendar time
    - **Property 24: Active time never exceeds calendar time**
    - **Validates: Requirements 17.9, 17.10**
    - `tests/property/test_p24_active_time.py`

  - [x] 10.6 Implement Track 4 metrics
    - `src/harness/metrics/track4.py::track4_metrics(line_counts, goals, cfg, confirmations)`: annotation lines per 1000 executable lines and per annotation-line category as decimal strings, with the annotation-line configuration version; zero executable lines → `not available`; Runtime_Check_Goals by the configured rule and never a user assertion; SPARK runtime-check and initialization totals and proved counts; Verus totals per confirmation H or the fully-proved-function fallback; counts over identifiable goals with the unidentified count when the Tool output does not tell
    - _Requirements: 18.1, 18.2, 18.4, 18.5, 18.6, 18.7, 18.9, 18.10, 18.11, 18.12, 18.13, 18.14_

  - [x] 10.7 Write unit tests for Test_Vector outcomes and Track 4 metrics
    - A flaky vector, a compile failure, a not-reached Work_Period, zero executable lines, the Verus per-assertion fallback
    - _Requirements: 10.14, 10.15, 17.14, 18.6, 18.13_

- [x] 11. Implement statistics, stability metrics, and performance metrics
  - [x] 11.1 Implement descriptive statistics
    - `src/harness/stats/descriptive.py::summarize(samples, censored=()) -> Summary` with median, IQR (quantile method declared in configuration), minimum, maximum, and count, computed with `Decimal` over integer samples and returned as decimal strings
    - _Requirements: 29.11, 33.2, 33.3_

  - [x] 11.2 Write property test for median range and order invariance
    - **Property 31: Median lies within range and statistics are order-invariant**
    - **Validates: Requirements 33.2, 33.3, 29.11**
    - `tests/property/test_p31_statistics.py`

  - [x] 11.3 Implement stability metrics
    - `src/harness/metrics/stability.py`: Mutated_Run pass or fail (Source_Mutation and Solver_Version_Change: fully verified; Query_Mutation and default-seed re-run: at least one decided goal and every decided goal passes, a goal passing when an applicable Solver proves its query within the base limits); per-query records; per-goal excluded or not-decided goals
    - StabilityDerivedRecord per Task, Tool, and Mutation family: counted runs exclude discarded, invalid, default-seed, reproduction, and all-not-decided runs; `not available` when none counted; per-goal Stability_Rate after mapping Source_Mutation goals back through the inverse rename map or permutation; time spread over counted seed-change runs with failing runs censored and timeouts counted; fewer than two runs → `not available`; per-goal time spread; discard counts per Source_Mutation kind
    - _Requirements: 28.10, 28.11, 29.1, 29.4, 29.5, 29.6, 29.7, 29.8, 29.9, 29.10, 29.11, 29.12, 29.13, 29.14, 29.15, 29.16, 29.17, 29.18_

  - [x] 11.4 Write property test for Stability_Rate
    - **Property 28: Stability_Rate is a proportion of counted runs**
    - **Validates: Requirements 29.5, 29.6, 29.8, 29.9**
    - `tests/property/test_p28_stability_rate.py`

  - [x] 11.5 Implement performance metrics
    - `src/harness/metrics/performance.py::performance_metrics(reps, batch, cfg, gate_view)`: wall-clock and CPU per timed repetition in repetition order (microseconds); median and spread over normally completed repetitions; ratio to the same-batch Unverified_Baseline median per baseline language; fewer than N completed marks median, spread, and ratios incomplete; a baseline that is not Eligible or has no completed repetition gives ratio `not available`; a crash or panic marks the run as a likely correctness bug; a median below the minimum repetition duration is marked for attention; build failures and failed repetitions recorded with cause
    - _Requirements: 32.18, 33.1, 33.2, 33.3, 33.4, 33.5, 33.7, 33.8, 33.9_

  - [x] 11.6 Write unit tests for stability and performance metrics
    - An incomplete Performance_Run, censored seed-change runs, a not-Eligible baseline, a discarded Source_Mutation excluded from the rate
    - _Requirements: 28.10, 29.12, 33.5, 33.7_

- [x] 12. Checkpoint - Ensure all tests pass
  - Ensure all tests pass, ask the user if questions arise.

- [x] 13. Implement Manual_Records, expressibility judgments, and enrollment
  - [x] 13.1 Implement Manual_Record validation
    - `src/harness/manual/validate.py::validate_manual(record, field_defs, registry, corpus) -> list[FieldError]`: required, empty, out-of-range, and undeclared fields; free text only in the rationale of an Expressibility_Judgment; reviewer IDs present in the read-only Reviewer_Registry with Tool_Community taken from it; unknown Task references; omitted-clause list for partially expressible judgments; single-Tool not-expressible confirmation; field-definition version recorded; rejected submissions leave the store unchanged
    - _Requirements: 19.1, 19.2, 19.3, 19.4, 19.5, 19.6, 19.9, 19.10, 19.11, 19.12, 19.13, 19.20_

  - [x] 13.2 Implement Expressibility_Judgment intake
    - `src/harness/manual/expressibility.py::submit_judgment(judgment)`: two distinct reviewers giving the judgment's classification with at least one in the judged Tool's community; a resubmission for the same Task, Neutral_Specification hash, and Tool must reference the most recent stored judgment; stored keyed by Task, hash, and Tool
    - _Requirements: 4.1, 4.2, 4.3, 4.4_

  - [x] 13.3 Implement Participant_Record intake
    - `src/harness/manual/participants.py::submit_participant(record)`: exactly one Arm; structured prior experience, developer status, training hours, and opaque materials and consent versions; a duplicate anonymized ID must reference the superseded record; records lock at the Participant's first Invocation_Record; a researcher amendment requires a reason and emits an `AmendmentStored` event for the deviation detector of task 14.8; no identity mapping is stored anywhere in the Harness
    - _Requirements: 19.7, 19.8, 19.14, 19.15, 19.16, 19.17, 19.18, 25.1_

  - [x] 13.4 Implement the counterbalancing scheme
    - `src/harness/enrollment/scheme.py::build_scheme(task_sets, k)`: balanced Latin square orders (m = k for even k, 2k with the mirror square for odd k); 4 cells of Tool order × Task-set assignment; entries in the design's fixed sequence `j → (cell j mod 4, order (⌊j/4⌋ + j mod 4) mod m)`, each naming Tool order, matched Task-set pair and its assignment, and the Task_Order
    - _Requirements: 25.3_

  - [x] 13.5 Implement enrollment
    - `src/harness/enrollment/enroll.py::enroll(participant, arm)`: novices get the next scheme entry round-robin with scheme version, entry, cell, and order index recorded; experts get a seeded random permutation with the seed recorded; enrollments failing any check are rejected with each failed check and no assignment; assignment changes after the first Invocation_Record only as researcher amendments with a reason, which emit an `AssignmentAmended` event
    - _Requirements: 25.2, 25.3, 25.7, 25.9, 25.11_

  - [x] 13.6 Implement the enrollment-close balance report
    - `src/harness/enrollment/balance.py::balance_report(enrollments, scheme)`: per-entry novice counts and max−min spread, per-cell counts, the orders used, and per Task set, Tool, Task, and position the number of novices with that Task at that position
    - _Requirements: 25.13_

  - [x] 13.7 Write property test for scheme balance
    - **Property 32: Latin-square scheme assignment stays balanced**
    - **Validates: Requirements 25.3, 25.13**
    - `tests/property/test_p32_latin_square.py`: random k and enrollment counts

  - [x] 13.8 Write unit tests for Manual_Records and enrollment
    - Each Manual_Record rejection with its report, the judgment replacement rule, Participant_Record locking and amendment, each enrollment rejection
    - _Requirements: 4.3, 19.11, 19.16, 19.17, 19.18, 25.7, 25.9_

- [x] 14. Implement the Protocol_Gate
  - [x] 14.1 Implement Gate_Decision construction and eligibility
    - `src/harness/gate/decision.py`: exclusion reasons `{class: invalid | unscored | flagged, code, detail}`; the inputs snapshot (Corpus version, config commit, Escape_Hatch_List version, Line_Classification_Rules version, Manual, correction, and derived record identifiers); `eligible = not reasons`; `latest_gate_decision(run_id)`; `eligibility(run_id) -> Eligible | Excluded | NotGated`; evaluation reads the latest correction content of every input record; a new Gate_Decision is appended only when Eligible status, reasons, or classes differ; nothing earlier is modified
    - _Requirements: 26.1, 26.2, 26.3, 26.4, 26.5, 26.6, 26.7, 26.10, 34.10_

  - [x] 14.2 Implement incompleteness consequences
    - `src/harness/gate/incompleteness.py::consequences(run, derived_records, cfg)` per the design's marker table: outcome-incomplete → invalid unless a newer derived record clears it; escape-hatch-incomplete and environment-incomplete → invalid with the lists; artifact-incomplete → invalid only for kinds required for re-derivation or reproduction; timing and line-count markers → affected metric `not available`; a check that cannot complete → invalid with a reason naming the check and cause
    - _Requirements: 23.9, 24.10, 26.11, 26.12, 26.13, 26.14_

  - [x] 14.3 Implement the specification freeze check
    - `src/harness/gate/freeze.py`: record the Frozen_Specification (hashes, qualified names, kinds, Element_Hashes) when an Equivalence_Sign_Off is accepted; `freeze_check(run, frozen, extractor)` per the design pseudocode comparing frozen elements only, with SPARK Global/Depends excluded unless the frame-condition opt-in applies; the frozen set in effect when the Run_Record was created, or the changed Translation for a Neutral-Specification-changing Change_Request; for a Source_Mutation the expected elements are derived by applying the recorded rename map or permutation
    - Not performed when no Frozen_Specification exists; parse failure → invalid with the check recorded as not completed; every compared element recorded with names, kinds, and both hashes; re-evaluation after a new sign-off uses the newly frozen elements and records a pass against a replaced freeze as such
    - _Requirements: 21.1, 21.2, 21.3, 21.4, 21.5, 21.6, 21.7, 21.8, 21.9, 21.10, 21.11, 21.12, 21.13, 21.14, 21.15, 21.16, 21.17, 28.7, 28.8, 28.9, 28.12, 28.13_

  - [x] 14.4 Implement the Test_Vector check and deferral
    - `src/harness/gate/test_vectors.py`: applies to Verification_Runs and Mutated_Runs only; the first evaluation of a Verification_Run is deferred until its Solution_Version's Test_Vector execution has a Gate_Decision, or until the configured timeout, after which missing results count as no recorded result; Mutated_Runs use the base run's Solution_Version results; flaky → fail; results from an invalid Test_Vector execution count as no recorded result; any fail, not run, or no recorded result → unscored listing each; otherwise passed with counts
    - _Requirements: 22.1, 22.2, 22.3, 22.4, 22.5, 22.6, 22.7, 22.8, 22.9_

  - [x] 14.5 Implement the environment and settings check
    - `src/harness/gate/environment.py`: image digest per run kind (alternate-Solver image for Solver_Version_Change); Prover_Settings equality against the Corpus declaration with the Solver seed left out for Mutated_Runs; Solver set equality apart from substituted alternates; In_Source_Limit over its cap; compiler flags for Test_Vector executions and Performance_Runs; Hardware_ID in the Hardware_Class; Corpus and config commits current in the Approved_Configuration_Log at the run's start; passed result and the declared values recorded
    - _Requirements: 23.1, 23.2, 23.3, 23.4, 23.5, 23.6, 23.7, 23.8, 23.10, 23.11_

  - [x] 14.6 Implement the Escape_Hatch check
    - `src/harness/gate/escape.py`: Verification_Runs and Mutated_Runs only (Mutated_Runs decided from the base run's inventory); unpermitted kinds and forbid-all policies → one flagged reason per occurrence identified by (kind, enclosing unit); over-maximum counts → one flagged reason per kind; a missing count or coverage record → invalid; coverage kinds counted as zero when the coverage check was not performed; passed otherwise; flagged records are never modified
    - _Requirements: 24.1, 24.2, 24.3, 24.4, 24.5, 24.6, 24.7, 24.8, 24.9, 24.11, 24.13, 24.14_

  - [x] 14.7 Implement Equivalence_Sign_Off processing
    - `src/harness/gate/signoff.py::submit_signoff(signoff)`: per-community distinct reviewer counts against the configured minimum; hashes equal to the current Task version; no reviewer assigned the Task; agreement and yes confirmations; single-Tool requirements; Track 4 size range; passing baseline Test_Vector results; Track 6 Change_Request sign-offs; rejected or unaccepted records stored with reasons; third-reviewer replacement for a dissent; accepted sign-offs recorded and the Frozen_Specification set through 14.3
    - Unscored reasons for a Run_Record without a matching accepted sign-off, for a superseded specification, and for a Solution_Version after a Neutral-Specification-changing Change_Request whose changed specification lacks a sign-off
    - _Requirements: 20.1, 20.2, 20.3, 20.4, 20.5, 20.6, 20.7, 20.8, 20.9, 20.10, 20.11, 20.12, 20.13, 20.14, 20.15, 20.16, 20.17, 20.18, 20.19, 20.20, 20.21, 20.23, 30.10_

  - [x] 14.8 Implement Protocol_Deviation detectors
    - `src/harness/gate/deviations.py`: unlogged work on a commit with no Invocation_Record; unlogged work at Work_Period end; Participant_Record amendment (from `AmendmentStored`); counterbalancing mismatch; out-of-order Task start; unequal training hours beyond the tolerance; invocation without enrollment, before enrollment, or outside the Task assignment; assignment amendment (from `AssignmentAmended`); reopening a closed Task outside a Repair; each ProtocolDeviation records its references and scope
    - _Requirements: 9.12, 17.17, 19.19, 25.4, 25.5, 25.6, 25.8, 25.10, 25.12_

  - [x] 14.9 Implement evaluation and re-evaluation
    - `src/harness/gate/evaluate.py::evaluate(run_id) -> GateDecision | NotGated | Deferred | None` per the design pseudocode: Reproduction_Runs return NotGated to the caller with no Gate_Decision, no reason, and no Refusal_Log entry; checks applied by run kind
    - `src/harness/gate/reevaluate.py`: trigger scopes for a stored judgment, a policy-changing Task version, a newly approved version, a Test_Vector execution Run_Record, a correction of a used record, a derived record, and an accepted sign-off; `manual_reevaluate(researcher_auth, run_ids, reason)` refuses without a reason and appends a ReEvaluationRecord
    - _Requirements: 20.22, 26.8, 26.9, 26.15, 26.16, 26.17, 26.18, 40.9_

  - [x] 14.10 Implement Reference_Solution_Version selection and Track 6 readiness
    - `src/harness/gate/reference.py::record_reference_solution(work_period)`: once a non-Repair Work_Period has ended and every Primary_Condition Verification_Run on its commits has a Gate_Decision, record the last commit whose run is fully verified and Eligible, or "no Reference_Solution_Version" (which also records "no Performance_Runs" for the Solution)
    - `track6_readiness(task)` records "not ready for Track 6" with each missing item
    - _Requirements: 26.19, 26.20, 30.11, 32.3_

  - [x] 14.11 Write property test for Gate_Decision determinism
    - **Property 12: Gate_Decision determinism**
    - **Validates: Requirements 26.4**
    - `tests/property/test_p12_gate_determinism.py`: `RuleBasedStateMachine` that generates Run_Records and input snapshots and evaluates twice

  - [x] 14.12 Write property test for Gate_Decision idempotence
    - **Property 13: Gate_Decision idempotence**
    - **Validates: Requirements 26.10**
    - `tests/property/test_p13_gate_idempotence.py`

  - [x] 14.13 Write property test for eligibility
    - **Property 14: Eligibility equals absence of exclusion reasons**
    - **Validates: Requirements 26.2**
    - `tests/property/test_p14_eligibility.py`

  - [x] 14.14 Write property test for Not_Gated records
    - **Property 15: Not_Gated is never Eligible**
    - **Validates: Requirements 26.7, 37.5**
    - `tests/property/test_p15_not_gated.py`: random interleavings of appends, Gate_Decisions, and reads; eligibility always from the newest Gate_Decision

  - [x] 14.15 Write property test for Reference_Solution_Version selection
    - **Property 33: Reference_Solution_Version is the last Eligible fully verified commit**
    - **Validates: Requirements 26.19, 26.20**
    - `tests/property/test_p33_reference_solution.py`: model-based against an independent scan of generated commit histories

  - [x] 14.16 Write unit tests for gate rules
    - Each exclusion reason with its code and class (Requirements 20, 21, 23, 24, 28), the deferred Test_Vector timeout path and later re-evaluation, a Reproduction_Run evaluation request, manual re-evaluation without a reason, each deviation detector
    - _Requirements: 22.2, 22.7, 23.1, 23.8, 24.3, 24.4, 24.5, 26.9, 26.18, 28.8_

- [x] 15. Checkpoint - Ensure all tests pass
  - Ensure all tests pass, ask the user if questions arise.

- [x] 16. Implement the parser helpers and Container_Image definitions (DD10)
  - [x] 16.1 Implement the Libadalang helper for Ada/SPARK
    - `src/harness/parsers/ada_lal.py`, run inside the SPARK image as `python -m harness.parsers.ada_lal --mode <mode> <files>`, emitting JSON valid against `helper_output.schema.json`
    - Modes: `elements` (qualified name from `p_unique_identifying_name` with the parameter-type profile, element kind, and the complete semantics-bearing canonical tokens; expression functions, predicates, contracts, and type invariants include the complete defining or contract expression plus the signature/type information needed to interpret it; comments and whitespace are dropped, identifiers and reserved words case-folded, literals kept, Global/Depends excluded unless opted in, and proof annotations and In_Source_Limits excluded); `units` (subprogram bodies including ghost and expression functions, with spans and compilation unit); `callgraph` (calls and lemma uses resolved by name resolution, including contracts and ghost code, plus package elaboration callees); `tokens`; `constructs` (spans for line classification); `bindings` (declarations and every reference bound to them); `regions` (declarative regions and the declaration dependency graph)
    - Build canonical streams by walking Libadalang parsed tokens/AST nodes, never source-text regular expressions; emit `incomplete_semantics` with the element and file when a complete stream cannot be produced
    - _Requirements: 1.16, 1.26, 11.22, 14.7, 15.1, 15.7, 21.2, 21.3, 21.4, 28.2_

  - [x] 16.2 Implement the `verus_syn` Rust helper binary
    - Cargo crate `tools/verus_syn_helper/` built against the pinned `verus_syn` with vendored dependencies (`cargo vendor`, `--offline`), with the same modes and JSON schema as 16.1
    - Qualified names from module path plus impl or trait context; element kinds for signatures, `requires`/`ensures`, spec functions, predicates, and type invariants; items outside every `verus!` invocation reported as executable units; calls and lemma uses including `by`/proof blocks; `macro_rules!` positions for reordering
    - For every Verus spec function or predicate, serialize from parsed `verus_syn` tokens/AST nodes the verification-relevant visibility and modifiers, name, generics, parameter and result types, `requires`, `ensures`, and `decreases` clauses, and the complete defining body or expression; for every type invariant, include the complete invariant expression; apply only the exclusions authorized by Decisions 226 and 234, reject signature-only output as `incomplete_semantics`, and use no source-text regular expressions
    - _Requirements: 1.16, 1.26, 11.22, 14.7, 15.1, 15.7, 21.2, 28.2_

  - [x] 16.3 Write the Container_Image definitions and the pinning script
    - Write `images/spark/Containerfile` (pinned GNAT and GNATprove, `gnatformat`/`gnatpp`, Libadalang with its Python binding, the Harness parser package), `images/verus/Containerfile` (pinned Verus and its Z3, `verusfmt`, rustc, the 16.2 helper), alternate-Solver image definitions per Tool, `images/baseline/Containerfile` (C compiler from the GNAT toolchain, Decision 68), and `images/r/Containerfile` (pinned R and lme4)
    - Write `scripts/pin_images.py` to build each image, inspect its digest, and write the `name@sha256:` digests into `config/images.toml`; Task 16 completes when the definitions and script are implemented and locally testable, without requiring unavailable external images or registries. Task 23.4 performs the actual environment-gated builds and pinning.
    - _Requirements: 5.1, 5.2, 5.3, 5.4_

  - [x] 16.4 Implement the parser bridge
    - `src/harness/parsers/bridge.py`: classes `LalBridge` and `VerusSynBridge` implementing every protocol of 6.1 by running the helpers through an injected `exec_fn(image, argv, files) -> bytes` (local subprocess in tests; the Podman executor of 19.1 in production), validating the JSON, and raising `ParseError` with the element, file, and parser message for parse failures or `incomplete_semantics`
    - Extend `src/harness/schemas/helper_output.schema.json` so each semantics-defining element carries the complete canonical token sequence and so `incomplete_semantics` names the element and file; schema validation must reject a successful signature-only element
    - _Requirements: 1.26, 21.16, 28.13_

  - [x] 16.5 Write property test for complete Element_Hash invariance and sensitivity
    - **Property 6: Complete Element_Hash and Specification_Hash are invariant under comments and whitespace but sensitive to semantic changes**
    - **Validates: Requirements 1.16, 1.17, 21.2, 21.5, 21.7**
    - `tests/property/test_p06_element_hash.py`: build the offline Verus helper locally and run it in-process on generated fixture Translations; changes to spec-function and predicate bodies/expressions, type-invariant expressions, contracts, generics, parameter/result types, and verification-relevant modifiers change the Element_Hash and fail the freeze check, including the concrete `{ 1 }` versus `{ 2 }` regression; comment and whitespace edits keep every hash; added elements are not compared; no signature-only output is acceptable
    - Keep the equivalent SPARK branch implemented under the `libadalang` marker; Task 23.5 performs its required native execution when the environment provides Libadalang

  - [x] 16.6 Write property test for Ada case invariance
    - **Property 7: Element_Hash is invariant under Ada identifier case changes**
    - **Validates: Requirements 1.16**
    - `tests/property/test_p07_ada_case.py` (marker `libadalang`): implement random case changes of identifiers and reserved words while keeping string and character literals unchanged; actual native execution is required by Task 23.5, not for Task 16 code completion

  - [x] 16.7 Write unit tests for the parser helpers
    - Overloaded Ada subprograms get distinct qualified names; package elaboration attribution; items outside `verus!` are listed; `ParseError` carries element, file, and message; a Verus spec function with `{ 1 }` and the same function with `{ 2 }` produce different complete canonical streams and hashes, while comment/whitespace-only variants do not; signature-only helper output is rejected
    - _Requirements: 1.16, 1.26, 11.22, 15.9_

- [x] 17. Implement Tool output parsers, `collect_metrics`, and re-derivation
  - [x] 17.1 Implement the GNATprove output parser
    - `src/harness/toolout/gnatprove.py`: per-goal records from SARIF (preferred) or `.spark` JSON through the field map in confirmation A (check kind, status, proving prover, file, line, enclosing subprogram or package); `gnatprove.out` summary table for the category cross-check; per-unit "incomplete because of errors" status and analyzed-subprogram list per confirmation M; `--report=statistics` steps and time per prover; `--output-header` command line for effective settings
    - _Requirements: 11.1, 11.5, 11.20, 12.4, 12.5, 12.6, 13.4, 15.26_

  - [x] 17.2 Implement the Verus output parser
    - `src/harness/toolout/verus.py`: `--output-json` `verification-results`, `func-details`, and `times-ms` through the schema in confirmation E; per-function verified and error counts; the analyzed function set; per-obligation status where confirmation H allows it; the stdout summary line as a cross-check; per-function SMT time
    - _Requirements: 11.21, 12.7, 13.4, 13.6, 18.12, 18.13_

  - [x] 17.3 Implement `collect_metrics`
    - `src/harness/metrics/collect.py::collect_metrics(archived_artifacts, solution, cfg, helpers) -> Metrics`: runs the Tool output parser, goals, categories, Task_Outcome, within-Tool counts, times, line classification, escape scanning, coverage, Entry_Point results, Test_Vector outcomes, Track 4 metrics, and environment capture over archived inputs only; assembles Incompleteness_Markers; records the Metric_Collector version; collects the same metrics for partially expressible Tasks and for Track 7 Tasks expressible in both Tools
    - _Requirements: 4.8, 4.11, 8.12, 40.1, 40.3_

  - [x] 17.4 Implement re-derivation
    - `src/harness/metrics/rederive.py::rederive(record_id, mc_version)`: re-derives every automatically collected metric of a Run_Record or Effort_Proxy record from archived artifacts, the Solution_Version, and recorded configuration versions; with the recorded version, report each differing metric and append an AuditRecord; with another version, append a DerivedMetricRecord (including re-derived Entry_Point results and cleared outcome-incomplete under a later goal-status map); missing or hash-mismatched inputs make the record not re-derivable with each bad input listed and no derived record stored
    - _Requirements: 11.26, 40.4, 40.5, 40.6, 40.7, 40.8, 40.12_

  - [x] 17.5 Write property test for re-derivation determinism
    - **Property 21: Metric re-derivation determinism**
    - **Validates: Requirements 40.1, 40.5**
    - `tests/property/test_p21_rederivation.py`: generated synthetic raw artifacts (SARIF, `.spark`, `gnatprove.out`, Verus JSON, timing files, Test_Vector outputs) with fake parser helpers; collect, store, re-derive, and compare byte-for-byte

  - [x] 17.6 Write unit tests for the output parsers
    - Golden outputs under `tests/fixtures/golden/` (synthetic until the confirmation experiments re-capture them): unmapped statuses, flow checks with no prover, package-attributed goals, Verus functions with errors
    - _Requirements: 11.4, 12.4, 12.7_

- [x] 18. Implement the Tool adapters
  - [x] 18.1 Define the adapter interface
    - `src/harness/adapters/base.py`: `ToolAdapter` protocol (`invoke`, `effective_settings`, `versions`, `capture_queries`, `replay_query`, `call_graph`, `analyzed_units`, `expected_artifacts`, `exit_class`) and `ToolRunResult`; every version-specific detail comes from the confirmations block; `exit_class(status)` maps through the configured exit-status map and returns error for an unlisted status
    - _Requirements: 8.7, 8.8_

  - [x] 18.2 Implement the GNATprove adapter
    - `src/harness/adapters/gnatprove.py::build_command(settings, cores, mode)`: never `--level`; explicit `--prover`, `--steps`, `--timeout`, `--memlimit`, `--proof=per_check:lazy`, `--counterexamples=off`, `--proof-warnings=off`, `-k`, `-j<cores>`, `-f`, `-U`, `--output-header`, `--report=statistics`; `--checks-as-errors=on` only when confirmation K shows unproved and error statuses stay distinct; never `--replay` or `--memcached-server`; `--debug-save-vcs` when the query-archiving scope selects the run; `--why3-conf` for the Z3_Only_Condition with Verus's Z3 or GNATprove's Z3 per confirmation D
    - Builds with the Corpus `gnat.adc` and `.gpr` from the run's commit in a fresh object directory; one SPARK Primary_Condition Solver set for every Task from confirmation C; effective settings and versions probed from the Tool
    - _Requirements: 1.12, 1.13, 6.1, 6.4, 6.5, 6.6, 6.7, 6.8, 7.1, 7.5, 7.6, 7.7, 7.8, 7.11_

  - [x] 18.3 Implement the Verus adapter
    - `src/harness/adapters/verus.py::build_command(settings, cores, mode)`: `--num-threads <cores>`, `--rlimit`, `--multiple-errors`, the recommends-check choice, `--output-json`; `--log smt` and `--log smt-transcript` when archiving queries; `-V no-solver-version-check` for Solver_Version_Change runs; `--smt-option smt.random_seed=N` for the whole-tool seed kind
    - Cargo builds with the Corpus `Cargo.toml` and `.cargo/config.toml` (vendored, `--offline`) in a fresh target directory; rejects a Z3_Only_Condition request for Verus
    - _Requirements: 1.14, 6.1, 6.4, 6.5, 6.6, 6.7, 6.8, 7.1, 7.12_

  - [x] 18.4 Implement baseline builders and test and performance builds
    - `src/harness/adapters/baseline.py`: C Unverified_Baselines in the baseline image and plain Rust baselines with the Verus image's rustc; test builds with runtime checks (SPARK) and overflow checks (Verus) using the declared flags and the Corpus Test_Driver; Performance_Configuration builds (SPARK checks on and suppressed, Verus release and release with overflow checks, baselines) with declared flags; compiler versions and flags reported
    - _Requirements: 5.3, 5.4, 10.6, 10.7, 32.4, 32.5, 32.10, 32.11_

  - [x] 18.5 Implement formatter adapters
    - `src/harness/adapters/formatters.py`: `GnatFormatter` (`gnatformat --pipe`, or `gnatpp` per configuration) and `VerusFormatter` (`verusfmt`) implementing the `Formatter` protocol inside the pinned images without touching the repository
    - _Requirements: 14.5_

  - [x] 18.6 Implement query capture
    - `src/harness/adapters/queries_verus.py`: split the incremental `--log smt` script into one standalone query per `check-sat` with its prelude and options, following Mariposa's splitting, keyed to the Verus function and query
    - `src/harness/adapters/queries_spark.py`: collect the per-prover files saved by `--debug-save-vcs` with the path pattern from confirmation B, each with its exact per-prover command line and limits, keyed to the Proof_Goal; both store queries as compressed SMT-LIB artifacts
    - _Requirements: 27.4, 35.3, 35.8_

  - [x] 18.7 Implement query replay
    - `src/harness/adapters/replay.py::replay_query(query, solver, limits)`: runs a saved query against a Solver with the base run's per-prover command line and limits (Verus rlimit scaled to Z3 `rlimit` per confirmation N), returning Solver name, version, result, and time; used by Query_Mutations and default-seed re-runs
    - _Requirements: 27.6, 27.12, 29.16_

  - [x] 18.8 Write unit tests for command builders
    - Exact switch sets from Prover_Settings for both Tools; forbidden switches never appear; core count passed to `-j` and `--num-threads`; Z3_Only for Verus rejected; Mariposa-style splitting on a synthetic multi-`check-sat` log
    - _Requirements: 6.7, 6.8, 7.12, 27.4_

- [x] 19. Implement Runner containers, network isolation, hardware checks, and preconditions
  - [x] 19.1 Implement the Podman executor
    - `src/harness/runner/podman.py`: references images only as `name@sha256:…`; `image_present(digest)`; `run(image, argv, mounts, cpuset=None)` always with `--network=none`; `exec` in a running container; container cgroup path discovery; rootful mode on measurement hosts
    - _Requirements: 5.1, 5.2, 5.3, 5.4, 5.5, 5.16_

  - [x] 19.2 Implement network-isolation verification
    - `src/harness/runner/network.py::verify_isolation(container)`: before the first process of any run, including Reproduction_Runs, check there is no default route and no reachable non-loopback address; on failure refuse with "network could not be disabled" and start no process
    - _Requirements: 5.16, 5.17_

  - [x] 19.3 Implement Hardware_Class checks
    - `src/harness/runner/hardware.py::check_host(cfg)`: legacy host checks implemented before Decision 236; Task 24.1 replaces this path with scored controller-plus-guest probes and the approved hardware-manifest exact-match check.
    - _Requirements: 5.7, 5.8, 5.9, 5.10, 5.11_

  - [x] 19.4 Implement preconditions and refusals
    - `src/harness/runner/preconditions.py::check(request, cfg, corpus) -> list[RefusalReason]`: image digest available and pinned; exactly one Hardware_Class; hardware checks; run-level limit declared; no uncommitted Corpus or config changes; no Prover_Settings supplied in the request (including from the Reproducer); declared Prover_Settings and Solver set present; Z3_Only Solver set is Z3 alone; exactly one Study_Phase for the Participant or period; Participant invocation limit and digest
    - `refuse(request, reasons)` appends a RefusalEntry (request, time, every reason) and returns it; no Tool, Solver, or compiler runs
    - _Requirements: 5.6, 5.10, 5.13, 6.3, 6.9, 7.10, 7.11, 8.5, 8.14, 8.17, 8.18, 9.6, 9.7, 9.14, 16.7_

  - [x] 19.5 Write unit tests for preconditions
    - Refusal-reason assembly with mocked digest, hardware, Git, and network probes, one test per reason, and a multi-reason refusal
    - _Requirements: 5.6, 5.10, 5.17, 6.3, 16.7_

- [x] 20. Implement CPU time accounting
  - [x] 20.1 Implement cgroup v2 total CPU sampling
    - `src/harness/cpu/cgroup.py::sample(container_cgroup)` reading `cpu.stat` `usage_usec` immediately before and after the Tool invocation; writes the samples into the run's raw timing file for 7.7
    - _Requirements: 13.3, 40.1_

  - [x] 20.2 Implement per-Solver CPU attribution
    - `src/harness/cpu/ebpf/solver_cpu.bpf.c` and `src/harness/cpu/ebpf_loader.py`: a cgroup-scoped accumulator on the `sched_process_exit` tracepoint that sums each exited task's run time by executable path (`z3`, `cvc5`, `alt-ergo`, `colibri`); `src/harness/cpu/taskstats.py` as the fallback; when neither works, the timing file records per-Solver CPU as unattributable
    - _Requirements: 13.5, 13.11_

  - [x] 20.3 Implement the Verus Z3 child-process cross-check
    - `src/harness/cpu/verus_z3.py`: per-process CPU of Verus's Z3 children from the accumulator, cross-checked against `RUSAGE_CHILDREN` for the direct parent/child case and against Verus's reported SMT time; the source used is recorded
    - _Requirements: 13.6_

  - [x] 20.4 Write unit tests for CPU accounting
    - `cpu.stat` parsing, accumulator output parsing, the fallback path that marks only Solver CPU unattributable
    - _Requirements: 13.3, 13.11_

- [x] 21. Implement Runner run execution, single-write assembly, invocations, Test_Vector executions, and crash recovery
  - [x] 21.1 Implement the Verification_Run executor
    - `src/harness/runner/verification.py::run_verification(task_v, tool, condition, solution_commit, corpus_commit, cfg_commit, study_phase)` per the design's single-write sequence: preconditions; Run_Record id, start timestamp, and Study_Phase; container started with isolation verified; Build_Files from the Corpus commit and their hashes; clean object directory; settings, Solver set, and core count from the Corpus and config commits; run-level limit that kills every process including Solvers; termination cause, exit status, and exit class; goal-results state; tree hashes at start and end; effective settings and versions; queries saved per the archiving scope
    - Archive every Raw_Artifact, then `collect_metrics`, then mark artifact-incomplete for missing expected kinds, then `assemble.py::assemble(applied, collected)` into one Run_Record appended in one authenticated call
    - _Requirements: 6.1, 6.4, 6.5, 6.6, 6.7, 6.8, 7.1, 7.2, 7.9, 8.1, 8.2, 8.3, 8.4, 8.6, 8.7, 8.8, 8.10, 8.11, 8.12, 8.13, 8.15, 8.16, 16.1, 16.4, 16.10, 35.2, 35.3, 35.7_

  - [x] 21.2 Implement the started-run journal and crash recovery
    - `src/harness/runner/journal.py`: durable local journal entry written at run start and cleared after the append; on Runner start, reconstruct and append once each journaled run with end timestamp `not available` and termination cause Runner interruption; the service rejects a duplicate
    - _Requirements: 8.1, 8.3, 8.9, 34.11_

  - [x] 21.3 Implement Participant invocations
    - `src/harness/runner/invocation.py::run_participant_invocation(participant, task_v, tool, workdir)`: pinned image without hardware checks; Corpus Prover_Settings under the Primary_Condition; invocation limit that kills every process; exactly one Invocation_Record with checked-source content hash, Task_Outcome or `not available`, exit status, wall-clock time only, a bounded output summary, and Study_Phase; no Raw_Artifacts archived
    - _Requirements: 5.12, 7.4, 9.2, 9.3, 9.4, 9.5, 9.8, 9.9, 9.10, 9.13, 13.9_

  - [x] 21.4 Implement Test_Vector executions
    - `src/harness/runner/test_vectors.py::run_test_vectors(target)`: one execution per Solution_Version after its first Verification_Run, and one per added or revised Unverified_Baseline or changed Test_Vector set; compile with the test-build flags and Corpus Test_Driver; run every applicable vector independently with its per-vector limit (applicability following the Change_Request rules); Track 7 Stress_Tests over the declared schedule count with each seed passed to the Test_Driver; Condition `not applicable`; Run_Record referencing the Verification_Run or baseline revision
    - _Requirements: 10.1, 10.2, 10.3, 10.4, 10.5, 10.6, 10.7, 10.9, 10.13, 10.14_

  - [x] 21.5 Implement Condition handling and supersession re-runs
    - `src/harness/runner/conditions.py`: the paired Z3_Only_Condition re-run after each Primary_Condition Verification_Run of a SPARK Task commit, recording both Z3 versions and the one used; Track 7 runs of a Task without both expressible judgments tagged single-Tool; on a Hardware_Class change in the Approved_Configuration_Log, re-run each affected run on the new class and append a SupersessionRecord
    - _Requirements: 4.10, 5.13, 5.14, 7.3, 16.3_

  - [x] 21.6 Write unit tests for run execution
    - With fake adapters and a fake executor: exactly one Run_Record per started run, the termination-cause priority order, no-results versus zero goals, partial results, artifact-incomplete before append, crash reconstruction, invocation records with no artifacts
    - _Requirements: 8.1, 8.3, 8.9, 8.10, 8.11, 9.10, 35.7_

- [x] 22. Checkpoint - Ensure all tests pass
  - Ensure all tests pass, ask the user if questions arise.

- [x] 23. Create integration fixtures and the confirmation harness
  - [x] 23.1 Write the fixture Tasks
    - `tests/fixtures/tasks/` in Corpus format, each with SPARK and Verus Translations, Build_Files, Test_Drivers, Test_Vectors, and expected results
    - Core fixtures: trivially provable; known unproved goal; runtime error or panic under a Test_Vector; Track 7 shared counter with a Stress_Test; an unanalyzed SPARK subprogram and a Verus exec item outside `verus!`; an overloaded Ada subprogram; paired Verus spec functions whose bodies are `{ 1 }` and `{ 2 }`; and equivalent SPARK expression-function, predicate, contract, and type-invariant semantic-change fixtures with comment/whitespace-only controls
    - Package elaboration fixtures: a library-level object initializer that needs a range check, a constrained library-level constant, a package body statement part, and a package nested in a subprogram
    - One fixture per candidate Escape_Hatch: SPARK `pragma Assume`, `Annotate (GNATprove, False_Positive)`, `Annotate (GNATprove, Intentional)`, `SPARK_Mode => Off`, `Skip_Proof`, `Skip_Flow_And_Proof`, an imported subprogram with a contract and no body; Verus `assume`, `admit`, `external_body`, `external`, `assume_specification`, `external_fn_specification`, `external_type_specification`, `exec_allows_no_decreases_clause`
    - Experiment-specific fixtures: a two-unit SPARK project with an ownership error in one unit (M), data and flow contracts (F), Verus overflow, bounds, and unwrap obligations (H), Verus module-level items such as exec `const`/`static` initializers, trait impls, type invariants, and `broadcast` groups (E), and a Tool-error case for each Tool (K)
    - _Requirements: 1.5, 1.6, 10.13, 15.7, 15.19, 15.20, 15.21_

  - [x] 23.2 Implement the development-profile controller, Linux worker boundary, platform locks, and restricted confirmation harness
    - Add project-local modules `src/harness/development/provider.py`, `platforms.py`, `comparability.py`, and `guest_probe.py`, following the interface patterns of sibling `src/scbench/worker/provider.py`, `platforms.py`, and `comparability.py` without importing sibling code. Support a macOS controller with a Podman Linux guest and a remote Linux worker; run guest probes inside Linux, not against macOS `/proc` or `/sys`.
    - Make `config/images.toml` active validated configuration referenced with a SHA-256 from `config/harness.toml`. Load locks by `(Execution_Profile, Tool, image role, OCI platform)`; keep development and scored `linux/arm64` locks separate; define alternate-Solver locks per Tool. Record selected platform-manifest digest, optional index digest, local image ID as a non-execution identifier, base-image platform-manifest digest, input-closure hash, observed versions, and platform. Reject fallback from an absent manifest digest to a local config image ID.
    - Extend `src/harness/confirm/runner.py` and the necessary Runner/config/image-lock paths so `run_experiment(item, profile)` permits only fixture acceptance, parser suites, image construction/probes, confirmation-harness development, and functional integration checks under the Development_Confirmation_Profile. Refuse participant, scored, mutation, performance, maintenance, and benchmark-reproduction activity. Archive evidence and golden output, but keep confirmation status `unconfirmed`.
    - Record controller OS/architecture, provider/version, guest kernel/OS/architecture, virtualization and emulation mode, CPU/RAM allocation, cgroup version, OCI platform identity, versions, and `development-noncomparable`; fail closed on missing or contradictory facts.
    - _Requirements: 5.18, 5.19, 5.20, 5.21, 5.22, 5.23, 5.24, 8.19, 8.20, 16.11, 16.12, 16.13, 16.14, 23.12, 23.13, 23.14, 23.15_

  - [x] 23.3 Write development-profile integration tests for fixture acceptance and basic functional runs
    - Under the Development_Confirmation_Profile, run every fixture Task through Corpus acceptance with the real parser helpers and formatters in pinned Linux images. On macOS, dispatch through the Podman Linux guest; a remote Linux worker uses the same provider interface. The trivially provable and known-unproved fixtures produce the expected functional outcomes and goal counts.
    - Include complete-semantics freeze regressions in both Tool images: Verus `{ 1 }` versus `{ 2 }` and equivalent SPARK expression-function, predicate, contract, and type-invariant changes must change the applicable hashes, while comment and whitespace changes must not.
    - Assert every resulting Run_Record carries complete development provenance, `development-noncomparable`, an unscored `development-noncomparable` Gate_Decision, and not-Eligible status. Assert retained timing never enters a Track_Report, Headline_Results, statistical test, or pilot report and appears only in the development-confirmation report or appendix.
    - _Requirements: 1.16, 1.17, 1.26, 11.16, 11.18, 21.2, 23.12, 23.13, 26.21, 37.30, 37.31, 37.32_

  - [x] 23.4 Build and lock native `linux/arm64` development images
    - Extend `scripts/pin_images.py` with explicit `profile` and `--platform` selection. Build the SPARK, Verus, per-Tool alternate-Solver, baseline, and R images for native development `linux/arm64` inside the Podman Linux guest or a remote Linux ARM64 worker. Do not create, replace, or approve scored locks.
    - Obtain image identity from raw registry/OCI descriptors with `skopeo inspect --raw` or an equivalent API. Record the selected platform-manifest digest and optional index digest separately from the local image ID, plus the base-image platform-manifest digest, input-closure hash, observed Tool/compiler/parser/Solver versions, and OCI platform. Round-trip the validated lock through the active `config/images.toml` reference.
    - Supply proprietary SPARK and Libadalang inputs through secret mounts or equivalent ephemeral descriptors after SHA-256 verification. Keep credentials outside commands and manifests. Reject archives with traversal, absolute paths, links, devices or special files, duplicate normalized paths, undeclared members, missing closure files, or an unexpected runtime closure before building or locking the image.
    - Missing registries or proprietary inputs may block only the affected image-specific case with a recorded external-prerequisite result. Such a result is not a successful image build, Tool run, or Tool Adapter confirmation; platform/provider/lock tests that do not require the missing input remain required.
    - _Requirements: 5.18, 5.20, 5.22, 5.23, 8.19, 16.11, 16.13, 16.14_

  - [x] 23.5 Run Libadalang and `verus_syn` parser suites inside pinned Linux images
    - With the available development images from 23.4, run the `libadalang`, `verus_helper`, and container parser tests inside the pinned SPARK and Verus Linux images, including Properties 6 and 7, helper-output schema validation, full-body/expression/contract extraction, the `{ 1 }` versus `{ 2 }` regression, and rejection of `incomplete_semantics`.
    - Host-native macOS Libadalang tests are optional developer conveniences and cannot satisfy this sub-task. Record actual guest, image, parser, and Tool versions and evidence as development-profile artifacts without changing any Tool Adapter confirmation status; Tasks 24–26 remain the only confirmation experiments.
    - Where a proprietary image input is unavailable, record the exact external prerequisite for that image-specific parser case and leave the case blocked; do not report the case as passed or confirmed.
    - _Requirements: 1.16, 1.26, 5.19, 8.19, 16.11, 16.14, 21.2, 21.16_

  - [x] 23.6 Validate development-profile provenance, timing exclusion, image locks, and failure behavior
    - Add unit and integration tests for controller/guest/provider/resource/cgroup/platform provenance; native ARM64 and emulated amd64 classification; mandatory unscored and not-Eligible gate behavior; development-report-only selection; and exclusion from every benchmark statistic.
    - Round-trip development and scored lock entries without field aliasing. Verify separate per-Tool alternate-Solver locks; raw-descriptor platform selection; optional index digest handling; local image ID separation; base digest and input-closure retention; profile/platform mismatch rejection; and that a development build cannot replace a scored native `linux/arm64` lock.
    - Test failures for a macOS-local scientific process, prohibited run kind, unsupported platform, missing guest fact, malformed descriptor, absent platform manifest, attempted config-ID fallback, missing or hash-mismatched secret input, unsafe archive member, and unexpected runtime closure. External-prerequisite results remain blocked and cannot set confirmation status to `confirmed`.
    - _Requirements: 5.21, 5.22, 5.24, 8.19, 8.20, 16.12, 16.13, 16.14, 16.15, 23.12, 23.13, 23.14, 23.15, 26.21, 37.30, 37.31, 37.32_

- [x] 24. Run the scored ARM64 Hardware_Class setup and GNATprove confirmation experiments
  - Sub-tasks 24.1–24.3 establish the scored Apple Silicon macOS controller plus Podman/libkrun native Linux ARM64 Hardware_Class and may complete independently of the licensed SPARK closure. The parent completes only after the complete SPARK closure exists and 24.4–24.10 run successfully. Development-profile evidence from Task 23 remains unscored and cannot set a confirmation to `confirmed`.

  - [x] 24.1 Implement scored macOS controller and Podman Linux ARM64 Hardware_Class support
    - Add `src/harness/worker/provider.py`, `controller_probe.py`, `guest_probe.py`, `hardware_manifest.py`, `platforms.py`, and `comparability.py`; the provider creates, inspects, starts, and connects to the Podman/libkrun VM, while probes use `system_profiler`, `sw_vers`, `pmset`, and thermal/load sources on macOS and `/proc`, `/sys`, `/etc/os-release`, `/etc/machine-id`, and cgroup v2 inside the guest.
    - Extend `src/harness/schemas/harness_configuration.schema.json`, `src/harness/config/model.py`, Run_Record schemas, and configuration loading for the reviewed, content-hashed Scored_Hardware_Identity_Manifest and every controller, guest, allocation, cgroup, cpuset, power, thermal/load, OCI platform, and image identity field. Record frequency-governor and SMT as not applicable on Apple Silicon.
    - Update `src/harness/runner/hardware.py`, `preconditions.py`, `podman.py`, and CPU accounting so ordinary runs require native `linux/arm64`, an exact approved manifest match, AC power and declared power mode, passing thermal/load checks, one measurement job in the VM, rootful Podman or confirmed delegated cgroups, guest cgroup v2 accounting, and the declared fixed cpuset.
    - Update `src/harness/gate/environment.py` and report-selection/provenance code so mismatches fail closed, emulated amd64 remains development-noncomparable, Development_Confirmation_Profile remains unscored, and Headline_Results select only matching ordinary-profile records. Add unit tests for missing/mismatched fields, macOS-native process rejection, manifest hashing/approval, and off-class reproduction timing.
    - _Requirements: 5.7, 5.8, 5.9, 5.10, 5.11, 5.13, 5.25, 5.26, 5.28, 8.21, 13.13, 13.14, 16.11, 16.12, 16.13, 16.16, 16.17, 23.7, 23.11, 23.16, 23.17, 26.22, 37.5, 39.10, 39.12_

  - [x] 24.2 Configure and approve the local Podman VM for scored runs
    - Use the scored worker provider to inspect the Apple Silicon controller, create or update the native Linux ARM64 Podman/libkrun VM, and configure fixed CPU/RAM allocation, guest identity, rootful Podman by default (or delegated cgroups only after equivalent enforcement is confirmed), cgroup v2, the Verification_Run cpuset, one fixed performance core, and the Track 7 multi-core cpuset.
    - Keep VM changes reversible and preserve existing images where possible. Verify AC power, the declared power mode, thermal/load policy, one measurement job in the VM, native `linux/arm64` without emulation, network isolation, and effective cpuset enforcement from inside the guest.
    - Generate the canonical Scored_Hardware_Identity_Manifest, record probe evidence as Raw_Artifacts, obtain the required review, content-hash the approved manifest, and make the approval reference available to scored preconditions without changing implementation or configuration outside this task execution.
    - _Requirements: 5.7, 5.8, 5.9, 5.10, 5.13, 5.26, 8.21, 16.11, 16.12, 16.13, 23.7, 23.11, 23.16, 23.17, 32.12, 32.13, 32.14, 32.20_

  - [x] 24.3 Build and lock available scored native `linux/arm64` image closures
    - Extend and run `scripts/pin_images.py` for the ordinary scored profile and native `linux/arm64`; independently build every available SPARK, Verus, per-Tool alternate-Solver, C baseline, and R/lme4 closure inside the approved guest, and write separate scored locks selected by platform-manifest digest without copying development locks.
    - Record the selected platform-manifest digest, optional index digest, local config ID as non-execution data, base platform-manifest digest, input-closure hash, observed Tool/compiler/parser/Solver/baseline/R versions, and the approved hardware-manifest reference. Reject emulation, incomplete runtime closure, local-ID fallback, unsafe archives, and profile aliasing.
    - For unavailable licensed or external SPARK/Libadalang, Verus, Solver, baseline, or R/lme4 inputs, append structured external-prerequisite entries naming the exact missing closure; do not create a successful image lock or confirmation. This sub-task may complete with documented blocked closures, but 24.4–24.10 cannot start until the SPARK closure exists.
    - _Requirements: 5.1, 5.2, 5.3, 5.4, 5.13, 5.25, 5.27, 8.21, 16.11, 16.13, 16.15, 16.17, 23.1, 23.11, 23.15, 23.16_

  - [x] 24.4 Confirm the GNATprove invocation
    - `src/harness/confirm/exp_gnatprove_invocation.py`: in the scored native `linux/arm64` SPARK image on the approved Hardware_Class, run a fixture with the explicit switch set, record effective settings from `--report=provers` and the `--output-header` command line, and record whether `--checks-as-errors=on` changes the exit status on the unproved fixture
    - _Requirements: 1.11, 6.4, 6.7, 6.8, 16.15_

  - [x] 24.5 Confirm item A: `gnatprove.out`, `.spark` files, and SARIF
    - `src/harness/confirm/exp_a.py`: record the `gnatprove.out` columns, SARIF schema, and `.spark` per-check fields; choose the per-goal source and field map; record elaboration attribution and the package-to-`P'Elab_Spec`/`P'Elab_Body` mapping
    - _Requirements: 11.5, 11.22, 11.24, 12.1, 12.10, 16.15_

  - [x] 24.6 Confirm item B: query-file retention and `--report=statistics`
    - `src/harness/confirm/exp_b.py`: run with `--debug-save-vcs --report=statistics` and record the saved-file path pattern, per-goal/per-prover mapping, and whether every tried prover's query is emitted
    - _Requirements: 13.4, 35.3, 16.15_

  - [x] 24.7 Confirm item C: default prover set and parallel-prover behavior
    - `src/harness/confirm/exp_c.py`: confirm the effective Solver set with `--report=provers`, record it as the SPARK Primary_Condition set, and record whether the proving Solver varies across repeated `-j` runs
    - _Requirements: 7.5, 7.6, 16.15_

  - [x] 24.8 Confirm item D: Why3 acceptance of Verus's pinned Z3
    - `src/harness/confirm/exp_d.py`: install Verus's pinned Z3 in the scored SPARK image, generate `--why3-conf`, run proved and known-unproved fixtures, and record which Z3 the Z3_Only_Condition uses
    - _Requirements: 7.7, 7.8, 16.3, 16.15_

  - [x] 24.9 Confirm item F: data and flow dependency categories
    - `src/harness/confirm/exp_f.py`: record whether Data Dependencies and Flow Dependencies remain separate and set the SPARK check-kind category map accordingly
    - _Requirements: 12.4, 12.5, 12.6, 16.15_

  - [x] 24.10 Confirm item O: SPARK query replay
    - `src/harness/confirm/exp_o.py`: for each bundled prover, save and replay the query under the recorded command and limits, confirm the result, and record the query format per Solver
    - _Requirements: 27.6, 27.7, 29.16, 16.15_

- [ ] 25. Run the confirmation experiments for the Verus adapter
  - All sub-tasks require an independently built and locked Verus native `linux/arm64` scored image, selected by platform-manifest digest, and an exact match to the approved Apple Silicon macOS controller plus Podman/libkrun Linux ARM64 Scored_Hardware_Identity_Manifest (markers `container`, `hardware_class`). They depend on 24.1–24.3 and the complete Verus closure. Development-profile artifacts remain unscored and cannot set a confirmation to `confirmed`.
  - [ ] 25.1 Confirm the Verus invocation
    - `src/harness/confirm/exp_verus_invocation.py`: record the effective settings, the rlimit scaling constant, and the `--output-json` schema from a fixture, and whether `--num-threads 1` is needed for reproducible per-Solver timing
    - _Requirements: 6.4, 6.7_

  - [ ] 25.2 Confirm item E: function granularity and goal attribution
    - `src/harness/confirm/exp_e.py`: record the per-function success mapping and function-path form; on the module-level fixture, record whether any obligation is reported outside `func-details` functions and set the module-level call-graph node flag
    - _Requirements: 11.21, 11.22, 11.24_

  - [ ] 25.3 Confirm item G: Verus Z3 as a separate process
    - `src/harness/confirm/exp_g.py`: measure the Z3 child's CPU through 20.2 and 20.3, compare it with Verus's reported SMT time, and record availability and the chosen source
    - _Requirements: 13.6, 13.12_

  - [ ] 25.4 Confirm item H: per-assertion results for Runtime_Check_Goals
    - `src/harness/confirm/exp_h.py`: on the overflow, bounds, and unwrap fixture under `--output-json --multiple-errors=<n>`, record whether every runtime-check obligation is enumerable with a status, and set the availability flag
    - _Requirements: 18.12, 18.13_

  - [ ] 25.5 Confirm item N: Verus query capture, splitting, and replay
    - `src/harness/confirm/exp_n.py`: capture `--log smt`, split per `check-sat` with 18.6, replay each query with 18.7 under the same limits, confirm the results match Verus's, and record the split rule, option set, and rlimit scaling
    - _Requirements: 27.4, 27.5, 35.3_

- [ ] 26. Run the cross-Tool confirmation experiments
  - All sub-tasks require independently built and locked SPARK and Verus native `linux/arm64` scored images and an exact match to the approved Apple Silicon macOS controller plus Podman/libkrun Linux ARM64 Scored_Hardware_Identity_Manifest. They depend on 24.1–24.3 and both complete Tool closures. Development-profile artifacts remain unscored and cannot set a confirmation to `confirmed`.
  - [ ] 26.1 Confirm item I: formatter determinism, with the Corpus_Freeze check
    - `src/harness/corpus/freeze_check.py::formatter_freeze_check(corpus, formatters)`: assert `format(format(x)) == format(x)` and byte-identical repeat output for every fixture and every accepted Translation using `--check`/`--pipe`; any failing file blocks Corpus_Freeze and is reported; `src/harness/confirm/exp_i.py` records the pinned formatter choice
    - _Requirements: 14.5_

  - [ ] 26.2 Confirm item J: candidate Escape_Hatch constructs
    - `src/harness/confirm/exp_j.py`: for each candidate fixture whose false check is accepted only because of the construct, confirm the pinned Tool accepts it without proof (with `--no-cheating` as a cross-check for Verus); move confirmed candidates into `config/escape_hatches/{spark,verus}.toml` as separate kinds
    - _Requirements: 15.19, 15.20, 15.21_

  - [ ] 26.3 Confirm item K: exit-status probing
    - `src/harness/confirm/exp_k.py`: drive each Tool through the fully proved, unproved, and Tool-error fixtures, with and without `--checks-as-errors=on` for GNATprove; write `config/exit_status/{spark,verus}.toml`; record whether a unit error gives an error-class status, and whether unproved and error statuses are distinct
    - _Requirements: 8.7, 8.8_

  - [ ] 26.4 Confirm item L: specification-element parsers
    - `src/harness/confirm/exp_l.py`: on the pinned images, confirm qualified names are unique across Ada overloads and Verus module/impl/trait paths; element kinds cover signatures, contracts, spec functions, predicates, and type invariants; complete semantics-bearing streams contain the required Verus bodies/expressions, contracts, generics, parameter/result types, and verification-relevant modifiers and the required SPARK defining/contract expressions and interpreting type information; Verus `{ 1 }` and `{ 2 }` and equivalent SPARK semantic changes hash differently; comments and whitespace remain invariant; and Ada tokens case-fold as specified. Record parser identity, version, element-kind map, and evidence hashes without inferring success from skipped local tests.
    - _Requirements: 1.16, 1.26, 21.2_

  - [ ] 26.5 Confirm item M: analysis-coverage reading
    - `src/harness/confirm/exp_m.py`: confirm the coverage check finds the unanalyzed SPARK subprogram and the item outside `verus!`; that a `SPARK_Mode => Off` unit is excluded as already in a span; that on the two-unit fixture with `-k` the other unit is analyzed, the erroneous unit is marked incomplete, the status and analyzed list are readable from `gnatprove.out` and cross-checked in `.spark`/SARIF, and every subprogram of that unit becomes an unanalyzed-unit occurrence; record the field maps
    - _Requirements: 15.7, 15.8, 15.9, 15.10, 15.26_

  - [ ] 26.6 Confirm item P: Solver query formats and seed support
    - `src/harness/confirm/exp_p.py`: for each Solver in the SPARK Primary set and for Verus's Z3, record the query format and whether it accepts a seed, using the results of 24.10 and 25.5
    - _Requirements: 27.7, 27.8, 27.13, 29.16_

- [ ] 27. Checkpoint - Ensure all tests pass, including the final scored native Linux ARM64 and Hardware_Class suites
  - Ensure all tests pass, ask the user if questions arise. Task 23 development evidence remains unscored and unconfirmed. Tasks 24–26 must use independently built native `linux/arm64` scored image locks and the approved, reviewed Apple Silicon macOS controller plus Podman/libkrun Linux ARM64 Scored_Hardware_Identity_Manifest. Only exact-matching ordinary-profile results may set confirmations to `status = "confirmed"`; incomplete licensed or external closures remain explicit blockers.

- [ ] 28. Implement the Scheduler
  - [ ] 28.1 Implement jobs, priorities, and the live queue
    - `src/harness/scheduler/jobs.py` and `scheduler.py`: job kinds and priorities 1 to 6 from the design (scored runs and Pre_Repair runs; Z3_Only re-runs; query archiving, Mutated_Runs, then Solver_Version_Change runs; Performance_Batches; Change_Request application; reproductions); `enqueue`, `next_for_host`, `start`, `complete`, `abandon`, each updating the queue row and appending one JobEvent with the produced record on finish or the reason on abandon; `depends_on` ordering (the Requirement 31.12 Verification_Run before the Pre_Repair run)
    - Capacity rules: one timed measurement job in the scored VM; a Performance_Batch reserves the VM; every dispatch requires an exact approved hardware-manifest match, AC power, passing thermal/load checks, guest cgroup v2, and the declared fixed cpuset; Participant invocations use the guest but are not timed measurements; retain the existing no-retry policy for scored measurements.
    - _Requirements: 8.9, 31.1, 31.12, 32.6_

  - [ ] 28.2 Implement the capacity model and backpressure
    - `src/harness/scheduler/capacity.py::capacity(cfg)`: run counts and scored-VM hours from the configured terms, including thermal/load-policy pauses, and queue-depth thresholds that preserve commit throughput with one timed job in the VM
    - _Requirements: 9.11, 10.1_

  - [ ] 28.3 Implement the scored-VM worker
    - `src/harness/scheduler/worker.py::run_worker(vm)`: verify the approved manifest and scored-VM reservation, reserve the next job, dispatch it to the Runner, and complete or abandon it with the produced record
    - _Requirements: 8.1, 8.13_

  - [ ] 28.4 Write unit tests for the Scheduler
    - Priority order, scored-VM exclusivity for batches, one timed job in the VM, manifest-check refusal, thermal/load pause behavior, retry policy, JobEvent history, and the design's worked capacity example (about 823 VM-hours with A1–A12)
    - _Requirements: 31.1, 32.6_

- [ ] 29. Implement the mutation engine
  - [ ] 29.1 Implement scope-aware identifier renaming
    - `src/harness/mutation/source_rename.py::mutate_rename(solution, resolver, seed)`: renamable set from the resolver's bindings, excluding names referenced by Test_Drivers or Build_Files, compilation-unit and package names bound to file names, and names whose binding crosses the Solution_Version boundary (vstd, Ada/SPARK libraries, library trait impl methods, overridings of library primitives); seeded draw; fresh names avoid every visible name, including Ada case-insensitive collisions, overload sets, and hiding; the map applies to declarations and every reference, including Specification_Elements; empty set → `MutationNotRun("no renamable declaration")`
    - _Requirements: 27.3, 27.11, 27.14, 27.18, 28.2_

  - [ ] 29.2 Implement dependency-respecting declaration reordering
    - `src/harness/mutation/source_reorder.py::mutate_reorder(solution, regions, seed)`: Ada legal orders are topological orders of each declarative region's dependency graph; Rust/Verus orders are any item order within a module except `macro_rules!` positions; seeded randomized topological sort redrawn while equal to the original; no second legal order → `MutationNotRun("no second legal order")`; permutation recorded
    - _Requirements: 27.3, 27.11, 27.14, 27.18_

  - [ ] 29.3 Write property test for renaming invertibility
    - **Property 20: Identifier renaming is invertible and binding-preserving**
    - **Validates: Requirements 28.2, 27.14**
    - `tests/property/test_p20_renaming.py` (markers `libadalang`, `verus_helper`): generated fixture Solutions run through the real resolver in-process; the inverse map restores the original token sequence and the binding graphs agree under the map

  - [ ] 29.4 Implement Query_Mutations
    - `src/harness/mutation/query.py`: symbol renaming, assertion shuffling, and Solver seed change applied to all saved queries of the base run in one Mutated_Run, using Mariposa's query rewriting vendored at a pinned commit; applicability per Solver from confirmations O and P (non-SMT-LIB format excludes renaming and shuffling; no seed excludes seed change); excluded Solvers recorded per Proof_Goal; a missing confirmation fact or missing saved queries → MutationNotRun with the reason
    - _Requirements: 27.4, 27.5, 27.7, 27.8, 27.13, 27.14, 27.18_

  - [ ] 29.5 Write property test for mutation regeneration determinism
    - **Property 19: Mutation regeneration determinism**
    - **Validates: Requirements 27.14**
    - `tests/property/test_p19_mutation_regen.py`: regenerate from recorded parameters and compare bytes with the archived mutant for generated sources and SMT-LIB queries

  - [ ] 29.6 Implement Mutated_Run execution
    - `src/harness/mutation/mutated_run.py`: candidate base run is the Primary_Condition Verification_Run on the Reference_Solution_Version, used only when its newest Gate_Decision is Eligible and fully verified; configured counts per kind; Primary_Condition with the base image, settings, and hardware; Mutation family, kind, and parameters recorded; mutated sources and queries archived
    - Source_Mutations compile and run the base Test_Vectors before the Tool; a compile or Test_Vector failure discards the run with its reason and ends it without the Tool; otherwise semantics preservation is recorded as passed
    - Query_Mutations send each goal's mutated query to every applicable Solver of the base Solver set within base limits, recording Solver and version per query and Solvers without a saved query; a seed-change batch includes one default-seed re-run to exactly the same Solvers; Solver_Version_Change runs use the alternate-Solver image, one run per alternate version; Query and Solver_Version_Change runs are semantics-preserving by construction
    - _Requirements: 5.2, 7.2, 27.1, 27.2, 27.5, 27.6, 27.9, 27.10, 27.11, 27.12, 27.15, 27.16, 27.17, 27.19, 27.20, 28.1, 28.3, 28.4, 28.5, 28.6_

  - [ ] 29.7 Write integration tests for Source_Mutations
    - Markers `container`, `hardware_class`: the compile and Test_Vector semantics-preservation path on fixture Tasks, a deliberately broken mutant discarded without running the Tool, and scope-aware renaming on the overloaded Ada fixture
    - _Requirements: 28.1, 28.3, 28.4, 28.2_

  - [ ] 29.8 Write unit tests for the mutation engine
    - Each MutationNotRun reason recorded as a MutationNotRunRecord and never counted as a discard; default-seed re-run Solver set equals the seed-change Solver set
    - _Requirements: 27.18, 27.19_

- [ ] 30. Implement the Change-Request applier and repair metrics
  - [ ] 30.1 Implement Change_Request application
    - `src/harness/maintenance/apply.py::apply_change_request(solution, cr, corpus_commit) -> AppliedCR | Refusal`: first position to the Reference_Solution_Version; the next position to the Repaired_Solution_Version, or to the previous Change_Request's Reference_Repaired_Version tagged restarted when not reached; the same Corpus version for every Solution of the Task; refuse without an accepted sign-off that covers the Change_Request, or before every earlier position is resolved; record a ChangeRequestApplication
    - Enqueue the Requirement 31.12 Verification_Run when needed, then the Pre_Repair_Verification_Run at priority 1 with the Change_Request fields in its Run_Record; open the Repair Work_Period only after that run's "finished" JobEvent
    - _Requirements: 30.4, 30.5, 30.6, 30.7, 30.8, 30.9, 30.12, 30.13, 31.1, 31.10, 31.12_

  - [ ] 30.2 Implement repair metrics
    - `src/harness/maintenance/repair.py`: Repaired_Solution_Version as the earliest version from the produced one whose Primary_Condition run is fully verified and Eligible, once the Repair Work_Period has ended and every run has a Gate_Decision; Broken_Goals through 9.5; added and deleted counted lines per Line_Category from the formatted diff; elapsed repair time from the application timestamp; Invocation_Record count and timestamps; the changes-Neutral-Specification declaration; whether the diff changes a specification element the Specification_Hash does not cover; not-reached values; RepairMetricRecord
    - _Requirements: 31.4, 31.5, 31.6, 31.7, 31.8, 31.9, 31.13_

  - [ ] 30.3 Write unit tests for maintenance
    - Restarted applications, refusal before earlier positions resolve, refusal without sign-off, not-reached repair metrics, the Pre_Repair ordering against the Repair opening
    - _Requirements: 30.8, 30.9, 30.12, 31.1, 31.8_

- [ ] 31. Implement the performance harness
  - [ ] 31.1 Implement the performance driver contract and timing shims
    - `corpus/shared/perf_shim/{c,ada,rust}/`: a shim each Test_Driver links in performance mode; one launch loads the Performance_Input untimed, runs the declared in-process warm-up iterations untimed, times one repetition of the kernel over the declared inner-loop count with `CLOCK_MONOTONIC` and `CLOCK_PROCESS_CPUTIME_ID`, and prints `wall_us`, `cpu_us`, and the output checksum as JSON
    - _Requirements: 32.8, 33.1_

  - [ ] 31.2 Implement the batch schedule
    - `src/harness/performance/schedule.py::batch_schedule(runs, N, warmups, scheme, seed)`: phase 1 runs the warm-up launches of every Performance_Run; phase 2 runs N randomized blocks, each holding one timed launch of every Performance_Run in an order drawn from the recorded seed
    - _Requirements: 32.6, 32.7_

  - [ ] 31.3 Implement core pinning
    - `src/harness/performance/pinning.py`: inside the scored native ARM64 guest, create one guest cgroup v2 subtree per batch and start each image container in it; use rootful Podman by default or the confirmed delegated-cgroup mode, enforce the approved single-core cpuset for non-Track-7 and multi-core cpuset for Track 7, and verify the effective cpuset for every launch
    - _Requirements: 13.13, 13.14, 32.13, 32.14, 32.19, 32.20_

  - [ ] 31.4 Implement `run_performance_batch`
    - `src/harness/performance/batch.py::run_performance_batch(reference_solution)`: for Tracks 1–4, and Track 7 Tasks expressible in both Tools; Performance_Runs for each Performance_Input in each Tool configuration and each baseline language; identical inputs for every configuration; same Hardware_Class; per-repetition limit plus the declared start-up allowance; checksum comparison with output-mismatch failures; build failures and crashes recorded; one Run_Record per Performance_Run with per-repetition samples and metrics from 11.5
    - _Requirements: 32.1, 32.2, 32.4, 32.5, 32.9, 32.12, 32.15, 32.16, 32.17, 32.18_

  - [ ] 31.5 Write unit tests for the batch schedule and limits
    - Every Performance_Run gets exactly N timed launches; warm-ups precede all timed launches; a launch over the limit is failed; a checksum mismatch is failed
    - _Requirements: 32.7, 32.15, 32.17_

  - [ ] 31.6 Write integration tests for pinning
    - Markers `container`, `hardware_class`: a single-core and a Track 7 core-set batch on a fixture Task, checking the cpuset of every launch
    - _Requirements: 32.13, 32.14, 32.19_

- [ ] 32. Checkpoint - Ensure all tests pass
  - Ensure all tests pass, ask the user if questions arise.

- [ ] 33. Implement the Reproducer
  - [ ] 33.1 Implement reproduction inputs
    - `src/harness/reproduce/inputs.py::inputs_from_record(run_record)`: image digest, Condition (including `not applicable`), Solution_Version commit, Task version, Corpus and config commits, and the per-run-kind inputs, taken only from the Run_Record and the referenced commits and artifacts; any missing value or unretrievable input → "cannot be reproduced" with each item listed and no run started; an unknown Run_Record identifier is reported
    - _Requirements: 6.2, 39.2, 39.3, 39.5, 39.15, 39.16, 39.17_

  - [ ] 33.2 Implement the reproduction comparator
    - `src/harness/reproduce/compare.py`: Verification_Run match on the Proof_Goal set (identity plus line number), each Goal_Outcome, and the Task_Outcome, listing differing goals and goals present in only one run; Mutated_Run and Test_Vector match on pass or fail and every vector and stress outcome; Performance_Run match on median within the performance tolerance; wall-clock and CPU recorded, reproduced, and delta with timing-tolerance match; comparisons marked as off the Hardware_Class when the host check failed
    - _Requirements: 11.8, 39.6, 39.7, 39.8, 39.9, 39.10, 39.11, 39.12_

  - [ ] 33.3 Implement `reproduce`
    - `src/harness/reproduce/reproducer.py::reproduce(run_id)`: starts a Reproduction_Run with no further input, passing the recorded Corpus commit as the only source of Prover_Settings; the Runner uses the recorded image, runs hardware checks and records them without refusing, and verifies network isolation; reports each Prover_Setting that differs from the record; stores the Reproduction_Run Run_Record referencing the original and a ComparisonRecord; the Gate reports Reproduction_Runs as not gated
    - _Requirements: 5.5, 5.10, 5.16, 39.1, 39.4, 39.13, 39.14_

  - [ ] 33.4 Write property test for comparator reflexivity and sensitivity
    - **Property 26: Reproduction comparison reflexivity and sensitivity**
    - **Validates: Requirements 39.6, 39.7, 39.9**
    - `tests/property/test_p26_repro_compare.py`

  - [ ] 33.5 Write unit tests for the Reproducer
    - Missing input lists, an unknown identifier, the settings-difference report, off-Hardware_Class marking
    - _Requirements: 39.4, 39.12, 39.15, 39.17_

- [ ] 34. Implement the Report_Generator, including the R/lme4 bridge
  - [ ] 34.1 Implement report data selection
    - `src/harness/report/select.py`: Eligible records only (Not_Gated is not Eligible); records and metrics wholly or partly from pilot records excluded; flagged records excluded from Headline_Results; incomplete performance metrics excluded; latest correction content; superseded runs excluded; one Metric_Collector version per report, with records lacking values for it listed as not re-derived; Eligible records with a Protocol_Deviation kept and marked for the sensitivity tables
    - _Requirements: 24.12, 33.6, 34.10, 37.5, 37.15, 37.26, 40.10, 40.11_

  - [ ] 34.2 Implement the secondary statistical tests
    - `src/harness/stats/inferential.py`: per-Task aggregation per the analysis plan; Wilcoxon signed-rank (`scipy.stats.wilcoxon`) over paired per-Task values; McNemar (`statsmodels`) over the declared per-Task binary; Cliff's delta or Hodges–Lehmann; seeded bootstrap confidence intervals; Holm correction over all tests of one Track_Report with unadjusted and adjusted p-values; results as decimal strings
    - _Requirements: 37.18, 37.19, 37.20, 37.21_

  - [ ] 34.3 Implement the R/lme4 bridge
    - `r/fit.R` reading `in.json` (formula, family, rows) and writing `out.json` (estimates, standard errors, confidence intervals, convergence diagnostics, R and lme4 versions) with `lmer(y ~ tool + (1 | participant) + (1 | task))` or `glmer(..., family = binomial(link = "logit"))`
    - `src/harness/stats/lme4_bridge.py::fit(model_spec, rows)` runs `Rscript fit.R in.json out.json` in the pinned R image with `--network=none`, only where the analysis plan says the sample allows it, and returns the result with the versions for the Track_Report
    - _Requirements: 37.22_

  - [ ] 34.4 Implement the common Track_Report content
    - `src/harness/report/track_report.py::track_report(track, mc_version)`: one report per requested Track; per-Tool distributions listing each value with its source record, count, and summary; one Headline_Results table per Property_Level (kept with exclusion counts when no main-phase Eligible record exists); single-Tool and partially expressible tables outside head-to-head comparisons; not-expressible and Task counts per Tool; exclusion counts per reason; Z3_Only secondary table; Effort_Proxies per Arm plus a labelled pooled secondary table; line-count comparisons per rules version; Protocol_Deviation counts and sensitivity tables; Entry_Point fraction as the only cross-Tool verification measure; single-Tool goal-count tables; Tool-shipped libraries; Track 5/6 Tasks in their home Track; permitted Escape_Hatch counts; provenance per Task; statistics from 34.2 and 34.3
    - Deterministic rendering to Markdown and JSON with sorted keys and stable ordering; Harness version and every used record identifier recorded; only the generation timestamp varies
    - _Requirements: 2.13, 4.9, 4.12, 4.13, 4.14, 4.15, 11.25, 11.28, 15.25, 37.1, 37.2, 37.3, 37.4, 37.6, 37.7, 37.8, 37.9, 37.10, 37.11, 37.12, 37.13, 37.14, 37.16, 37.17, 37.23, 37.24, 37.25, 37.29_

  - [ ] 34.5 Implement Track-specific report content
    - `src/harness/report/track_content.py`: Test_Vector counts, performance tables including the Verus release build with overflow checks, and per-run Entry_Point fractions for Tracks 1–4; Track 2 not-expressible and partially expressible lists; Track 3 per-Property_Level outcomes and Functional_Correctness effort; Track 4 annotation density and single-Tool Runtime_Check_Goal tables; Track 5 Mutated_Run listing, Stability_Rates per family in separate tables, and counts of goals affected by excluded Solvers; Track 6 Broken_Goals and repair metrics; Track 7 Coverage_Matrix with not-judged entries and Track_1_Metrics; absent or `not available` values shown as such with the reason
    - _Requirements: 4.16, 38.1, 38.2, 38.3, 38.4, 38.5, 38.6, 38.7, 38.8, 38.9, 38.10, 38.11, 38.12, 38.13, 38.14, 38.15, 38.16, 38.17_

  - [ ] 34.6 Implement the pilot report
    - `src/harness/report/pilot.py::pilot_report()`: a separate report that presents pilot-phase Run_Records and Invocation_Records and metrics derived from them, and leaves out main-phase records
    - _Requirements: 37.27, 37.28_

  - [ ] 34.7 Write property test for Track_Report determinism
    - **Property 25: Track_Report determinism**
    - **Validates: Requirements 37.11**
    - `tests/property/test_p25_report_determinism.py`: generated record sets; the R bridge replaced by a deterministic fake

  - [ ] 34.8 Write unit tests for statistics and reports
    - Wilcoxon, McNemar, Cliff's delta, Hodges–Lehmann, and Holm against reference values; pilot exclusion; the empty Headline_Results case; an `r_image` integration test of the lme4 bridge on a small data set
    - _Requirements: 37.13, 37.18, 37.19, 37.21, 37.22, 37.26_

- [ ] 35. Implement CSV and JSON exports
  - [ ] 35.1 Implement export views and filters
    - `src/harness/export/views.py`: the full audit view (every Run_Record, Invocation_Record, Manual_Record, Gate_Decision, and Protocol_Deviation, including superseded and correction records); the current-records view (latest correction content, newest Gate_Decision only, superseded Run_Records left out); Track, Task, Tool, and date-range filters; derived metric values with source record identifiers; each Run_Record's current Gate_Decision and Eligible or Not_Gated status
    - _Requirements: 36.1, 36.2, 36.3, 36.4, 36.5, 36.6_

  - [ ] 35.2 Implement the JSON export
    - `src/harness/export/json_export.py`: JCS records with the schema version, Harness version, and included record identifiers; deterministic ordering; an incomplete write reports the export as failed and names it
    - _Requirements: 36.7, 36.9, 36.10, 36.11, 36.12_

  - [ ] 35.3 Implement the CSV export and reader
    - `src/harness/export/csv_export.py`: one CSV per record type, list-valued fields in long-format child files keyed by parent identifier, large content as artifact hashes, an absent sentinel distinct from the empty string, the schema version and Harness version; `read_csv_export(dir)` reconstructs records for round-trip checks; incomplete writes reported
    - _Requirements: 36.7, 36.8, 36.9, 36.10, 36.11, 36.13_

  - [ ] 35.4 Write property test for JSON round trip
    - **Property 16: JSON export round trip**
    - **Validates: Requirements 36.12**
    - `tests/property/test_p16_json_roundtrip.py`

  - [ ] 35.5 Write property test for CSV round trip
    - **Property 17: CSV export round trip**
    - **Validates: Requirements 36.13**
    - `tests/property/test_p17_csv_roundtrip.py`

  - [ ] 35.6 Write property test for export determinism
    - **Property 18: Export determinism**
    - **Validates: Requirements 36.10**
    - `tests/property/test_p18_export_determinism.py`

- [ ] 36. Implement the Participant_Environment proxy
  - [ ] 36.1 Implement the proxy commands
    - `src/harness/participant/proxy.py`: `start_task` appends a Task_Start_Event; `verify` forwards to `run_participant_invocation` inside the pinned image; `commit` records the receipt time and VCS timestamp and enqueues the commit's Verification_Run at priority 1; the Participant token's only capability is the append-only invocation and commit endpoint; each Participant reaches only their own Solution repositories; a Repair accepts no invocation or commit before its Pre_Repair run has finished
    - _Requirements: 9.1, 9.2, 9.11, 17.4, 31.1_

  - [ ] 36.2 Implement the Work_Period lifecycle
    - `src/harness/participant/workperiod.py`: Work_Periods for Tasks and Repairs end on declared done, budget expiry (per-Track or per-Change_Request budget timer), giving up, or withdrawal, appending a WorkPeriodEnd with time and cause
    - _Requirements: 17.13_

  - [ ] 36.3 Write unit tests for the proxy
    - Capability limits of the Participant token, cross-Participant repository access refused, Repair invocations blocked until the Pre_Repair run finishes, budget expiry
    - _Requirements: 9.2, 17.13, 31.1_

- [ ] 37. Checkpoint - Ensure all tests pass
  - Ensure all tests pass, ask the user if questions arise.

- [ ] 38. Wire the components together
  - [ ] 38.1 Implement the composition root
    - `src/harness/app.py::build_app(repo, config_commit, role)`: constructs Config, a `StoreClient` per component principal, the Artifact_Archive, the Corpus loader with `LalBridge`/`VerusSynBridge` and the formatter adapters over the Podman executor, the Metric_Collector, Protocol_Gate, Scheduler, Runner and adapters, CPU accounting, mutation engine, Change-Request applier, performance harness, Reproducer, Report_Generator, and exporters
    - _Requirements: 8.12, 40.1_

  - [ ] 38.2 Implement the event layer
    - `src/harness/events.py` subscribes to store notifications and routes: Run_Record written → Gate evaluation; first Verification_Run of a Solution_Version ended → Test_Vector execution job; SPARK Task-commit Primary run ended → Z3_Only job; Test_Vector Run_Record → re-evaluation of that Solution_Version's runs; Work_Period ended → Reference_Solution_Version; Reference_Solution_Version recorded → query-archiving run under the reduced scope, Track 5 Mutated_Runs, the Performance_Batch, and the first Track 6 Change_Request; Repaired version or not reached → next Change_Request; Repair ended → repair metrics
    - Also: judgment stored, policy-changing Task version, newly approved version, correction, derived record, and accepted sign-off → re-evaluation scopes; Unverified_Baseline added or Test_Vectors changed → baseline Test_Vector execution; Hardware_Class change → re-runs and supersession; `AmendmentStored` and `AssignmentAmended` → deviation detectors; periodic chain verification and chain-head checkpoints at the configured interval
    - _Requirements: 5.13, 7.3, 9.11, 10.1, 10.3, 19.19, 20.22, 25.10, 26.8, 26.15, 26.19, 27.1, 30.4, 30.7, 30.8, 31.9, 32.1, 32.2, 34.13, 35.4_

  - [ ] 38.3 Implement the CLI
    - `src/harness/cli.py::main` with subcommands `store serve`, `store verify`, `store checkpoint`, `corpus accept`, `corpus freeze-check`, `config approve`, `confirm run`, `enroll`, `enroll close`, `submit judgment|signoff|participant`, `scheduler work --host`, `gate reevaluate --reason`, `rederive`, `reproduce <run_id>`, `report track|pilot`, `export`, `archive package`
    - _Requirements: 25.13, 26.16, 35.11, 36.1, 37.1, 39.1, 40.4_

  - [ ] 38.4 Write integration tests for the event layer
    - With fake Tool adapters and an in-memory executor: each routed event produces the expected job or record exactly once, and no event is dropped across a service restart
    - _Requirements: 10.1, 26.8, 26.15, 26.19_

- [ ] 39. Run a scripted mini-pilot over the fixture Tasks end to end
  - [ ] 39.1 Build the pilot fixture corpus and configuration
    - `tests/e2e/pilot/`: one fixture Task per Track 1, 2, 3, 4, and 7, with one Task selected for Track 5 and one for Track 6 (a two-step Change_Request_Series); Study_Phase pilot for every scripted Participant and for the period; small mutation counts, N, and warm-up counts; reduced query-archiving scope; a declared reproduction match-rate threshold; accepted sign-offs and judgments submitted through the normal intake
    - _Requirements: 8.15, 8.16, 37.26_

  - [ ] 39.2 Implement scripted participants
    - `src/harness/pilot/bots.py`: one expert per Tool and two novices, enrolled through the normal enrollment path; scripted sequences from fixture snapshots that start Tasks, invoke the Tools, and commit, including a known-unproved commit, a commit that changes a frozen element, a commit with an unpermitted Escape_Hatch, a give-up, and Repairs that commit the Reference_Repaired_Version
    - _Requirements: 9.1, 9.11, 25.2, 25.3, 25.11_

  - [ ] 39.3 Implement the pilot acceptance checker
    - `src/harness/pilot/acceptance.py::check(store, archive)`: every started run produced exactly one Run_Record; every Run_Record other than a Reproduction_Run has a Gate_Decision; metric re-derivation, mutant regeneration, report and export regeneration, chain verification, chain-head checkpoints, and artifact hashes all match exactly; the Verification_Run reproduction match rate meets the declared threshold and every mismatch is recorded with its comparison details; no pilot record appears in any Track_Report table
    - _Requirements: 8.1, 26.8, 34.13, 35.12, 36.10, 37.11, 37.26, 39.6, 40.5_

  - [ ] 39.4 Write and run the mini-pilot end-to-end test
    - `tests/e2e/test_mini_pilot.py` (markers `container`, `hardware_class`): runs the full flow with the real pinned images and the Scheduler worker, covering enrollment, invocations, commits, scored runs under both Conditions, gating including the deferred Test_Vector path, Reference_Solution_Version selection, stability, performance, and maintenance fan-out, Track and pilot reports, exports, reproduction of every Eligible fully verified Verification_Run, and finally 39.3's acceptance check
    - _Requirements: 7.3, 10.1, 22.2, 26.19, 27.2, 30.4, 32.1, 37.27, 39.1_

- [ ] 40. Final checkpoint - Ensure all tests pass
  - Ensure all tests pass, ask the user if questions arise.

## Notes

- All tasks and sub-tasks are required, including every unit test, property test, and integration test; none may be skipped.
- The confirmation experiments (Tasks 24–26) and mini-pilot (Task 39) must run. Task 23 retains unscored Development_Confirmation_Profile evidence and separate development locks. Task 24.1 adds the scored controller/guest code without reopening completed Tasks 5, 19, or 23; Task 24.2 approves the reversible local Podman VM configuration and hardware manifest; Task 24.3 builds every available scored native `linux/arm64` closure and records unavailable SPARK/Libadalang, Verus, Solver, baseline, or R/lme4 inputs as structured external prerequisites. The Task 24 parent remains incomplete until the full SPARK closure exists and 24.4–24.10 run. Tasks 25–26 and Task 39 use only independently built scored native `linux/arm64` locks and the approved Apple Silicon macOS controller plus Podman/libkrun Linux ARM64 Hardware_Class. Development or emulated evidence cannot confirm an adapter.
- Each of Correctness Properties 1–35 has exactly one property-test sub-task, placed next to the code it checks; each runs at least 100 Hypothesis examples.
- Formatter idempotence is a Corpus_Freeze check (26.1), not a property test.
- Each task references specific requirement criteria for traceability; checkpoints sit after the storage layer (5), the Metric_Collector (12), the Protocol_Gate (15), the Runner (22), the confirmations (27), the derived-run components (32), the reporting layer (37), and at the end (40).

## Task Dependency Graph

```json
{
  "waves": [
    { "id": 0, "tasks": ["1.1"] },
    { "id": 1, "tasks": ["1.2", "1.3", "2.1"] },
    { "id": 2, "tasks": ["1.4", "2.2", "3.1", "6.1", "11.1", "13.4", "31.1"] },
    { "id": 3, "tasks": ["1.5", "3.2", "6.2", "7.1", "7.7", "7.9", "8.1", "8.4", "10.1", "11.2", "11.5", "16.1", "16.2", "19.1", "19.3", "34.2"] },
    { "id": 4, "tasks": ["1.6", "3.3", "7.2", "7.3", "7.8", "8.2", "8.3", "8.5", "9.1", "9.3", "11.3", "16.3", "16.4", "19.2", "20.1", "28.2", "31.2", "31.3", "33.2"] },
    { "id": 5, "tasks": ["3.4", "7.4", "7.5", "7.10", "8.6", "8.7", "9.2", "9.4", "10.6", "11.4", "11.6", "16.6", "16.7", "17.1", "17.2", "20.2", "29.1", "29.2", "33.4", "34.3"] },
    { "id": 6, "tasks": ["3.5", "7.6", "9.5", "10.7", "17.6", "20.3", "29.3"] },
    { "id": 7, "tasks": ["3.6", "9.6", "20.4"] },
    { "id": 8, "tasks": ["3.7", "3.8", "3.9", "4.1", "6.3", "6.6", "10.2", "13.1", "13.5", "14.1", "19.4", "33.1"] },
    { "id": 9, "tasks": ["4.2", "4.3", "6.4", "10.3", "10.4", "10.5", "13.2", "13.3", "13.6", "14.2", "14.4", "14.5", "14.6", "17.3", "19.5"] },
    { "id": 10, "tasks": ["4.4", "6.5", "13.7", "13.8", "14.8", "17.4", "18.1"] },
    { "id": 11, "tasks": ["6.7", "6.8", "14.3", "17.5", "18.2", "18.3", "18.4", "18.5", "23.1"] },
    { "id": 12, "tasks": ["14.7", "16.5", "18.6", "21.3"] },
    { "id": 13, "tasks": ["14.9", "18.7", "18.8", "21.1"] },
    { "id": 14, "tasks": ["14.10", "21.2", "21.4", "21.5", "23.2", "28.1"] },
    { "id": 15, "tasks": ["14.11", "14.12", "14.13", "14.14", "14.15", "14.16", "21.6", "23.4", "28.3", "30.1", "31.4", "34.1", "35.1", "36.1"] },
    { "id": 16, "tasks": ["22"] },
    { "id": 17, "tasks": ["23.3", "23.5", "28.4", "30.2", "31.5", "31.6", "34.4", "34.6", "35.2", "35.3", "36.2"] },
    { "id": 18, "tasks": ["23.6", "32"] },
    { "id": 19, "tasks": ["24.1", "30.3", "34.5", "35.4", "35.5", "35.6", "36.3"] },
    { "id": 20, "tasks": ["24.2", "34.7", "34.8"] },
    { "id": 21, "tasks": ["24.3"] },
    { "id": 22, "tasks": ["24.4", "24.5", "24.6", "24.7", "24.8", "25.1", "25.2", "25.3", "25.5", "26.1", "26.2", "26.4"] },
    { "id": 23, "tasks": ["24.9", "24.10", "25.4", "26.3", "26.5", "29.4"] },
    { "id": 24, "tasks": ["26.6", "29.5", "29.6"] },
    { "id": 25, "tasks": ["27"] },
    { "id": 26, "tasks": ["29.7", "29.8", "33.3"] },
    { "id": 27, "tasks": ["33.5"] },
    { "id": 28, "tasks": ["37"] },
    { "id": 29, "tasks": ["38.1"] },
    { "id": 30, "tasks": ["38.2"] },
    { "id": 31, "tasks": ["38.3"] },
    { "id": 32, "tasks": ["38.4", "39.1", "39.3"] },
    { "id": 33, "tasks": ["39.2"] },
    { "id": 34, "tasks": ["39.4"] },
    { "id": 35, "tasks": ["40"] }
  ]
}
```
