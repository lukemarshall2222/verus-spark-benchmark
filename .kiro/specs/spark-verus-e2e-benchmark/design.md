# Design Document

## Overview

The Harness is a batch, record-oriented measurement pipeline. It does not host the verifiers; it drives them, parses their output, and writes immutable evidence. Everything a reader could want to audit, re-derive, or reproduce is derived from three durable stores: a Git repository (Corpus plus Harness_Configuration), an append-only hash-chained Results_Store owned by a single-writer service, and a content-addressed Artifact_Archive.

The design goal that shapes every component is the single-write Run_Record (Requirement 8, Decision 200): a run produces exactly one immutable record, written once after metric collection and artifact archiving finish. Nothing downstream mutates a Run_Record. Gate outcomes, corrections, re-derivations, supersessions, and reproductions are all *separate* records that reference it. This turns "did the result change?" into "which referencing record is newest?", which is append-only and therefore auditable.

### Primary data flows

The experiment runs as a pipeline of record-producing stages. Each arrow is a reference in the Results_Store, not a mutation. The Scheduler (below) owns the ordering of every run so that timed measurements never share a host.

1. **Participant work → invocations and commits.** A Participant works in the remote Participant_Environment. Every Tool call passes through the Runner, which writes an Invocation_Record (uncommitted work) or refuses and writes a Refusal_Log entry (Requirement 9). A commit enqueues a scored Verification_Run.
2. **Scored Verification_Runs.** The Runner executes each committed Solution_Version in a platform-locked native `linux/arm64` Container_Image inside the approved Podman/libkrun guest under the Primary_Condition (and, for SPARK commits in a Task Work_Period, a paired Z3_Only_Condition re-run; Requirement 7, Decision 75), after exact controller/guest manifest checks and with network access disabled (Requirement 5 criteria 7–17, Decisions 233 and 236).
3. **Metric collection and archiving.** The Metric_Collector parses Tool output into Goal_Outcomes, categories, times, line counts, the Escape_Hatch inventory (including the analysis-coverage check), the Entry_Point call-graph result, and the Test_Vector outcomes; the Artifact_Archive stores the Raw_Artifacts content-addressed. Incompleteness_Markers are decided here.
4. **Run_Record written once.** The Runner assembles applied values (settings, commit) and collected values (versions, metrics, markers) into one Run_Record and appends it through the Results_Store service (Requirement 8 criteria 12–13, Decision 81).
5. **Protocol_Gate.** On write, the Gate evaluates the Run_Record (deferring a Verification_Run until its Test_Vector execution is gated; Requirement 22 criterion 2) and appends a Gate_Decision listing every exclusion reason with its class. Eligibility is read from the newest Gate_Decision (Requirement 26 criterion 7).
6. **Per-commit Test_Vector executions, then derived runs.** The Test_Vector execution of a committed Solution_Version is performed per commit, right after that commit's first Verification_Run ends (Requirement 10 criterion 1), independent of gating; its Run_Record is what the Verification_Run gate waits on (Requirement 22 criterion 2). Separately, when the Gate records a Reference_Solution_Version at Work_Period end, the stability, performance, and maintenance runs fan out: Z3_Only re-runs (already paired at commit time), Mutated_Runs (source/query/solver-version; Requirement 27), Performance_Batches (Requirement 32), and Change_Request maintenance Repairs (Requirements 30–31).
7. **Reports, exports, reproduction.** The Report_Generator reads Eligible Run_Records and derived metric records into Track_Reports and CSV/JSON exports; the Reproducer re-runs any Run_Record from its own recorded inputs and writes a comparison record.

### What the design adds on top of the requirements

The requirements deliberately leave parsing, storage, scheduling, and tool-output specifics to design. This document fixes: the technology stack; the component boundaries and interfaces (including a Scheduler and a single-writer Results_Store service); the on-disk Corpus layout and every record schema with its hash chaining; the per-element specification-freeze, analysis-coverage, Entry_Point call-graph, line-classification, goal-matching, scope-aware mutation, effort, statistics, and reproduction algorithms; and the resolution (by current documentation plus a required confirmation experiment) of every item in the Introduction's "Tool behavior to confirm in design" list. Provisional values stay in configuration with stated defaults; unconfirmed tool details live in versioned configuration so the pipeline needs no code change when the pilot settles them.

Decision 235 introduced the Development_Confirmation_Profile for unscored fixture work. Decision 236 promotes the macOS controller plus Podman/libkrun native Linux ARM64 guest architecture to the official scored path. The macOS process plans, probes, and dispatches; every Tool, Solver, compiler, parser helper, Test_Driver, baseline, performance kernel, R/lme4 process, and confirmation experiment executes in a platform-locked native `linux/arm64` image inside the guest. A reviewed, content-hashed Scored_Hardware_Identity_Manifest defines the complete controller, guest, allocation, cgroup, cpuset, platform, and image identity. Ordinary runs are comparable only on an exact manifest match. Development locks remain separate, development runs remain unscored, and emulated `linux/amd64` remains `development-noncomparable`.

## Technology Choices

Each choice is a design decision (DD) the user can override. None is implied by the requirements; the workspace is empty, so the stack is chosen here.

**DD1 — Harness language: Python 3.12.** The Harness is glue: it schedules jobs, launches containers, parses heterogeneous tool output, computes hashes and statistics, and writes records. Python's subprocess/`resource`/`tomllib` support, its SMT-LIB and JSON tooling, and the scientific stack (NumPy/SciPy/statsmodels for Wilcoxon, McNemar, Holm, and bootstrap; Requirement 37 criteria 18–21) make it the lowest-risk fit. The Harness never needs to be fast; the Tools dominate wall-clock. Parsing that must run inside a Tool image is delegated to small Rust helper binaries built into those images (DD10). *Change trigger:* if parsing throughput on the full corpus becomes limiting, isolate hot parsers, not the whole Harness.

*Change from the earlier draft: mixed-effects models run in R's lme4, not statsmodels.* statsmodels has no frequentist GLMM with crossed random effects. Its `MixedLM` expresses crossed effects only indirectly, as variance components inside one all-covering group, and its binomial mixed GLM (`BinomialBayesMixedGLM`) is fitted by Bayesian methods (variational Bayes or a Laplace/MAP approximation) ([statsmodels MixedLM](https://www.statsmodels.org/stable/mixed_linear.html); [statsmodels mixed GLM](https://www.statsmodels.org/stable/mixed_glm.html)). The primary models of Requirement 37 criterion 22 therefore use lme4 ([lme4, CRAN](https://cran.r-project.org/package=lme4)): `lmer` for continuous outcomes and `glmer` with `family = binomial(link = "logit")` for binary outcomes, both with crossed random intercepts `(1 | participant) + (1 | task)`. lme4 runs in a pinned R Container_Image whose digest is part of the Harness_Configuration. The Report_Generator calls it through `Rscript` with a JSON input file (model formula, family, data rows) and reads a JSON output file (estimates, standard errors, confidence intervals, convergence diagnostics), and it records the R version and the lme4 version that the image reports in the Track_Report. Wilcoxon, McNemar, bootstrap, and Holm stay in SciPy/statsmodels.

**DD2 — Property-based testing: Hypothesis.** Mature stateful testing (`RuleBasedStateMachine`) fits the append-only store and gate state; `@example` pins regressions; shrinking is strong. Minimum 100 iterations per property (configurable up), per the testing strategy.

**DD3 — Containers and execution profiles: OCI images pinned by platform-manifest digest, run in a Podman/libkrun Linux ARM64 guest.** Ordinary benchmark runs use the approved Apple Silicon macOS controller class and a pinned native Linux ARM64 Podman VM. The scored worker runs rootful Podman inside the VM; a delegated-cgroup mode is allowed only after a confirmation proves equivalent cgroup v2 and cpuset control. Every scientific process runs inside a native `linux/arm64` OCI image with `--network=none`; no benchmark process executes natively on macOS. The ordinary and Development_Confirmation profiles select separate platform-aware locks even though both may use `linux/arm64`. A selected platform-manifest digest is the execution identity; an OCI config image ID is recorded separately and is never accepted as a manifest digest. Emulated `linux/amd64` remains development-only and noncomparable. *Change trigger:* site policy mandating another VM or OCI provider behind the same provider and provenance interfaces.

**DD4 — Corpus and Harness_Configuration: one Git repository, two top-level directories.** Decision 70 fixes this: `corpus/` and `config/` in one repo; each Run_Record records the repo commit plus a tree hash of each directory (Requirement 16 criterion 4). Git gives immutable content-addressed history, tree hashes for free, and signed tags for the Approved_Configuration_Log and the chain-head checkpoints (DD5). Solutions live in per-Participant Git repositories so commits, timestamps, and diffs are first-class (Requirements 9, 14, 17, 31). Offline dependencies are vendored into the Corpus (item on offline runs below). *Change trigger:* none expected; Git is load-bearing for reproduction.

**DD5 — Results_Store: a single-writer service over SQLite (WAL), with a PostgreSQL migration path.** The store is append-only and hash-chained. One process (the Results_Store service) owns the database file and is the *only* writer; every component appends through an authenticated API (mutual TLS, or signed per-component and per-person tokens), never by opening the file. The service enforces: unique record ids, append-only (reject `UPDATE`/`DELETE`), the record hash chain, the correction-chain and Data_Steward rules, and the Audit_Log (Requirement 34). The one mutable table the service holds is the Scheduler's live job queue (Scheduling algorithm). The queue is operational state outside the evidence hash chain; every job transition is also appended as an immutable, hash-chained `JobEvent` record. The Participant_Environment holds only an append-only invocation/commit capability; it cannot write any other record type. The chain head is anchored (Security section): the service periodically signs the current chain-head hash with a researcher-held key and publishes the signed checkpoint outside the store (a signed tag in the Corpus repo, and in the published archive), so wholesale recomputation of the chain is detectable. The database file is never the security boundary; the service is. *Rationale over alternatives:* a pile of JSON files cannot enforce the chain or answer report queries; letting every component open the file directly makes "append-only" unenforceable. *Change trigger:* write concurrency beyond one host → move the same service onto PostgreSQL behind the identical API.

**DD6 — Artifact_Archive: content-addressed blob store on the filesystem.** Requirement 35 and Decision 199 require deduplicated, content-addressed storage with compression for SMT-LIB and a publishable package. Files are stored under `archive/<hash[:2]>/<hash>` with a metadata row per artifact entry written through the Results_Store service (kind, content hash, Run_Record id). SMT-LIB is zstd-compressed. A publication package is a manifest plus blobs for Zenodo deposit. *Change trigger:* total size beyond a single volume → object storage behind the same interface.

**DD7 — Identifiers and hashes.** Record identifiers are UUIDv7 (time-ordered, collision-free without coordination). Content hashes are SHA-256 — the one hash function for Element_Hash, Specification_Hash, artifact content hashes, Build_File and Test_Driver hashes, and the record hash chain, so there is a single integrity primitive to reason about.

**DD8 — Reuse parsers, formatters, mutators, and statistics; do not hand-roll.** Specification-element extraction and canonical token sequences come from real parsers (DD10). Line counting uses the pinned `gnatformat`/`gnatpp` and `verusfmt` in the Container_Images (Decision 119). SMT-LIB query splitting and mutation reuse the Mariposa approach and its query-rewriting rather than a bespoke S-expression editor ([Mariposa, CMU](https://www.andrew.cmu.edu/user/bparno/papers/mariposa.pdf)). Statistics use SciPy/statsmodels, and R lme4 for the mixed-effects models (DD1). Canonical JSON uses an RFC 8785 (JCS) implementation. The Harness does not reimplement provers, parsers, formatters, or statistical tests.

**DD9 — Serialization and canonical encoding.** Records serialize to canonical JSON. The canonical form is RFC 8785 JSON Canonicalization Scheme (JCS) over records that contain **no binary floating-point numbers**: times are integer milliseconds (and integer microseconds where a field needs sub-millisecond resolution), and derived statistics (medians, IQRs, ratios, rates, annotation-lines-per-KLOC) are serialized as decimal strings with a fixed, configuration-declared precision. Hashing a record hashes its JCS bytes, so the record hash is well defined and insensitive to key order, and the JSON export is a faithful round trip (Requirement 36 criterion 12). Task definitions and Harness_Configuration are authored in TOML for human review and validated against schemas on Corpus acceptance. ([rfc8785, PyPI](https://pypi.org/project/rfc8785/))

**DD10 — Specification-element and call-graph parsing via in-image Rust/Ada helpers.** Specification-element extraction, complete canonical token sequences, and call graphs are produced by real parsers invoked inside each Tool image and emitting JSON the Harness consumes:
- **Ada/SPARK: Libadalang.** Libadalang parses Ada and resolves names; `p_unique_identifying_name`/`p_fully_qualified_name` yield a qualified name that, for subprograms, includes the parameter-type profile, which disambiguates overloads ([Libadalang Python API](https://docs.adacore.com/live/wave/libadalang/html/libadalang_ug/python_api_ref.html)). The Harness calls Libadalang from Python inside the SPARK image. For an expression function, predicate, contract, or type invariant, the helper walks the parsed Libadalang nodes and serializes the complete defining expression or contract expression together with the signature or type information needed to interpret it. It never derives a canonical stream with source-text regular expressions.
- **Verus: `verus_syn`.** The exact crate is `verus_syn`, the fork of `syn` that Verus itself uses to parse the contents of the `verus!` macro ([verus_syn, lib.rs](https://lib.rs/crates/verus_syn); it is a dependency of `verus_builtin_macros`). Because `verus_syn` is a Rust library, the Verus image ships a small Rust helper binary (built against the pinned `verus_syn`) that parses the Solution's Rust files and emits, per Specification_Element, its qualified name, element kind, and complete canonical token sequence as JSON on stdout; the Harness calls this binary. For a spec function or predicate, the helper serializes from parsed `verus_syn` tokens or AST nodes the verification-relevant visibility and modifiers, name, generics, parameter and result types, `requires`, `ensures`, and `decreases` clauses, and the complete defining body or expression. For a type invariant, it serializes the complete invariant expression. A signature-only representation is invalid. (`verusfmt`'s own `pest` grammar is a formatter grammar, not a semantic parser, so it is not used for extraction.)

The helper-output schema requires, for every item, the qualified name, element kind, complete canonical token sequence, source span, and the call/lemma-use edges needed for the Entry_Point call graph (Key Algorithms). The schema distinguishes extraction success from `incomplete_semantics`, which names the element, file, and parser limitation; Corpus acceptance rejects the latter under Requirement 1 criterion 26. Canonical streams may exclude only comments, whitespace, optional SPARK Global/Depends contracts, proof annotations, and In_Source_Limits as Decisions 226 and 234 authorize. Content from external sources is paraphrased for compliance with licensing restrictions.

## Architecture

### Component map

```mermaid
flowchart TB
  subgraph Repo["Git repo (DD4)"]
    Corpus["corpus/ (Task defs, Test_Vectors,\nUnverified_Baselines, Change_Request_Series,\nvendored deps)"]
    Config["config/ (Harness_Configuration)"]
  end
  subgraph Env["Participant_Environment (remote, pinned image)"]
    PProxy["Participant proxy\n(all Tool calls via Runner)"]
  end
  SolRepos["Solution repos (Git, per Participant/Task/Tool)"]

  Loader["Corpus loader / validator\n(+ parser helpers DD10)"]
  Sched["Scheduler\n(durable job queue; one timed job in scored VM)"]
  Runner["Runner + Tool adapters\n(GNATprove, Verus, baseline builders,\nquery capture/replay, --network=none)"]
  Mut["Mutation engine\n(scope-aware source / query / solver-version)"]
  CRA["Change-Request applier"]
  Perf["Performance harness\n(cgroup cpuset pinning, in-process timing)"]
  MC["Metric_Collector\n(per-Tool parsers, coverage check,\ncall-graph attribution, CPU accounting)"]
  Gate["Protocol_Gate"]
  RS[("Results_Store SERVICE\n(single writer; append-only,\nhash-chained records + JobEvents;\nlive job queue outside the chain;\nauthenticated API)")]
  AA[("Artifact_Archive\n(content-addressed)")]
  ACL["Approved_Configuration_Log\n+ signed chain-head checkpoints"]
  Rep["Reproducer"]
  RG["Report_Generator\n(Track_Reports, CSV/JSON export)"]

  Corpus --> Loader
  Config --> Loader
  Loader --> Sched
  PProxy --> Runner
  SolRepos --> Runner
  Sched --> Runner
  Runner --> MC
  Mut --> Runner
  CRA --> Runner
  Perf --> Runner
  MC --> AA
  MC --> Runner
  Runner -- "single append (API)" --> RS
  PProxy -- "invocation/commit append only (API)" --> RS
  RS --> Gate
  Gate --> RS
  Gate -- "records Reference_Solution_Version" --> Sched
  Sched --> Mut
  Sched --> Perf
  Sched --> CRA
  ACL --> Gate
  ACL --> Runner
  RS --> Rep
  Rep --> Sched
  Rep --> RS
  RS --> RG
  AA --> RG
  RS --> MC
```

### macOS controller and native Linux ARM64 worker boundary

The controller/worker boundary is primary for scored execution and also supports the Development_Confirmation_Profile. Project-local modules in `src/harness/worker/` own the scored path; the existing `src/harness/development/` modules remain the restricted development adapter. The scored provider creates, inspects, starts, and connects to one Podman/libkrun VM. The controller probes use `system_profiler`, `sw_vers`, `pmset`, and explicit thermal and load probes. Guest probes execute inside Linux and inspect `/proc`, `/sys`, `/etc/os-release`, `/etc/machine-id`, cgroup v2, CPU/RAM allocation, and the effective fixed cpuset. No scientific process runs in the macOS process namespace.

```mermaid
flowchart LR
  Mac["Apple Silicon macOS controller\nAC power, power mode, thermal/load probes"] --> Provider["harness.worker.provider\ncreate/inspect/start Podman/libkrun VM"]
  Provider --> GuestProbe["harness.worker.guest_probe\n/proc, /sys, machine-id, cgroup v2, CPU/RAM"]
  Mac --> HostProbe["harness.worker.controller_probe\nsystem_profiler, sw_vers, pmset, thermal/load"]
  HostProbe --> Manifest["Scored_Hardware_Identity_Manifest\nreviewed + content-hashed"]
  GuestProbe --> Manifest
  Manifest --> Compare["harness.worker.comparability\nexact-match, fail closed"]
  Compare --> Guest["native Linux ARM64 guest\nrootful Podman, fixed cpuset, network none"]
  Guest --> Processes["Tool, Solver, compiler, parser helper,\nTest_Driver, baseline, performance, R/lme4, confirmations"]
  Processes --> Evidence["ordinary Run_Record + Raw_Artifacts\nbenchmark-comparable only on exact match"]
```

`ScoredWorkerProvider` exposes `inspect_controller()`, `inspect_vm()`, `create_or_update_vm(spec)`, `start_vm()`, and `execute_in_image(profile, image_lock, argv, cpuset)`. VM configuration changes are explicit and reversible; the provider preserves existing images where possible. `ControllerProbe` records Mac model/SoC, architecture, macOS version/build, AC-power state, power mode, thermal state, and load. `GuestProbe` records Podman client/server and provider/libkrun versions, VM and guest machine identities, kernel/OS/architecture, virtualization and emulation mode, allocated CPUs/RAM, cgroup version, rootful/delegated-cgroup mode, effective cpuset, and supported OCI platforms. `HardwareManifestBuilder` emits a canonical, content-hashed manifest for review and approval. `ComparabilityClassifier` requires every observed field to match that approved manifest and the scored image lock; missing or contradictory facts refuse a scored run. Frequency-governor and SMT fields are explicitly not applicable on Apple Silicon rather than inferred.

Scored execution requires native `linux/arm64`, rootful Podman inside the VM by default, the declared fixed guest cpuset, one measurement job in the VM, AC power, the declared power mode, and passing controller thermal/load checks. A delegated-cgroup mode is acceptable only when a scored confirmation verifies cgroup v2 CPU accounting and cpuset enforcement. Track 7 uses the declared multi-core guest cpuset; all other Performance_Runs use one declared guest core. Emulated `linux/amd64` is never scored. The Development_Confirmation_Profile follows the separate development lock and allowlist, remains unscored, and can retain evidence for incomplete image closures.

### Responsibilities and interfaces

Interfaces are given as Python-ish signatures; they are contracts, not final types.

**Corpus loader / validator.** Reads a Corpus commit into validated in-memory Task definitions; enforces Requirements 1–3 field, format, floating-point, Property_Level, and Track-content checks; invokes the parser helpers (DD10) to extract each Translation's Specification_Elements and to compute Element_Hashes and the Specification_Hash of each Translation (Requirement 1 criteria 16–17); computes the Neutral_Specification hash (Requirement 1 criterion 29) and Track 4 KLOC (Requirement 3 criterion 11) on acceptance; rejects a Task whose Translation cannot be parsed (Requirement 1 criterion 26). Acceptance is a Git operation: a Task version is a repo state that passes validation and gets a version identifier (Requirement 1 criterion 15).
- `load_corpus(repo, commit) -> Corpus`
- `validate_task(defn) -> list[FieldError]` (empty ⇒ acceptable)
- `spec_elements(task_version, tool) -> list[SpecElement]` and `spec_hash(task_version, tool) -> sha256`

**Scheduler.** Turns every pending unit of work into exactly one scheduled job (Scheduling algorithm). The live queue (each job's state: pending, reserved, running, done, or abandoned) is mutable operational state that the Results_Store service holds outside the evidence hash chain. Each transition of a job is also appended as an immutable `JobEvent` record (enqueued, reserved on the scored VM, started, finished, abandoned) that references the job. It enforces one timed measurement job in the VM, Performance_Batch exclusivity, the fixed-cpuset reservation, job priorities, retry policy, and backpressure. It is the only component that tells the Runner to start a non-interactive run; Participant invocations use the same native ARM64 guest and image locks but bypass timed-job scheduling and do not contribute benchmark timing.
- `enqueue(job) -> job_id`; `next_for_host(host) -> Job | None`; `start(job_id) -> None`; `complete(job_id, outcome) -> None`; `abandon(job_id, reason) -> None` (each call updates the live queue row and appends one `JobEvent`)

**Scored worker, development provider, and probes.** `src/harness/worker/provider.py`, `controller_probe.py`, `guest_probe.py`, `hardware_manifest.py`, `platforms.py`, and `comparability.py` implement ordinary scored execution. The provider creates, inspects, starts, and connects to the Podman/libkrun VM; controller and guest probes observe the fields listed above; the manifest module generates and verifies the reviewed content-hashed hardware identity; the platform loader selects a native `linux/arm64` scored lock; and the classifier returns either an exact scored match or an invalid result with every mismatch. Existing `src/harness/development/` provider paths retain the Development_Confirmation_Profile allowlist and always return `development-noncomparable`. No development result can become Eligible or set a confirmation to `confirmed`.
- `scored_provider.inspect_controller() -> ControllerObservation`; `inspect_guest() -> GuestObservation`; `create_or_update_vm(spec) -> ReversibleChangeSet`; `execute_in_image(lock, argv, cpuset) -> RawRun`
- `build_hardware_manifest(controller, guest, policy) -> ScoredHardwareIdentityManifest`; `approve_hardware_manifest(manifest, reviewers) -> ApprovedManifestRef`
- `select_image_lock(profile, tool, role, platform="linux/arm64") -> OCIPlatformIdentity`; `classify_scored(observation, manifest, lock) -> ExactMatch | Invalid`
- `classify_development(observation, lock) -> DevelopmentNonComparable | Invalid`

**Runner + Tool adapters.** The only component that launches a Tool, Solver, compiler, parser helper, Test_Driver, baseline, performance kernel, R/lme4 process, or confirmation experiment. Before an ordinary run it verifies the approved scored hardware manifest against controller probes (`system_profiler`, `sw_vers`, `pmset`, thermal/load) and guest probes (`/proc`, `/sys`, machine-id, cgroup v2, allocation, cpuset); checks native `linux/arm64`, AC power, power mode, VM exclusivity, rootful or confirmed delegated cgroups, image locks, and commit cleanliness; and refuses on any missing or mismatched fact. It verifies network isolation before the first process (Requirement 5 criterion 17), applies commit-pinned settings, imposes limits, records full provenance, and assembles the single Run_Record. Development requests go through the restricted development provider and remain unscored.
- `run_verification(task_v, tool, condition, solution_commit, corpus_commit, cfg_commit, study_phase) -> RunRecord`
- `run_participant_invocation(participant, task_v, tool, workdir) -> InvocationRecord | Refusal`
- `run_test_vectors(ref_run_or_baseline) -> RunRecord`
- `refuse(request, reasons) -> RefusalEntry`

**Tool adapters (GNATprove, Verus, baseline builders).** Convert Tool invocation and output into a `ToolRunResult` the Metric_Collector consumes, and expose effective-settings and version probes (Requirement 6 criterion 4, Requirement 16). Each adapter owns the explicit invocation switches (GNATprove and Verus invocation items), the query-capture switch and the query-replay path, the call-graph extraction, the exit-status map, and the expected Raw_Artifact kinds. Unconfirmed behaviors are read from the confirmations block, not branched in code (Tool Adapters section).
- `ToolAdapter.invoke(cmd_env) -> RawRun` (stdout/stderr, exit status, artifact paths, timing files)
- `ToolAdapter.effective_settings(workdir) -> dict`; `ToolAdapter.versions(image) -> {...}`
- `ToolAdapter.capture_queries(workdir) -> list[QueryFile]`; `ToolAdapter.replay_query(q, solver, limits) -> SolverResult`
- `ToolAdapter.call_graph(solution) -> CallGraph`; `ToolAdapter.analyzed_units(raw) -> set[UnitId]`

**Metric_Collector + per-Tool parsers.** Pure functions from archived Raw_Artifacts + Solution_Version + configuration versions to metrics: Goal_Outcomes and counts (Requirement 11), category counts (Requirement 12), times and CPU accounting (Requirement 13), line classification (Requirement 14), Escape_Hatch/In_Source_Limit inventory and the analysis-coverage check (Requirement 15), Entry_Point call-graph attribution (Requirement 11 criteria 22–28), environment capture (Requirement 16), Effort_Proxies (Requirement 17), Track 4 metrics (Requirement 18), and Manual_Record validation (Requirement 19). Purity is a requirement: Requirement 40 demands every automatically collected metric be re-derivable from archived inputs with no Tool invocation.
- `collect_metrics(raw, solution, cfg) -> Metrics`; `classify_lines(files, rules_version) -> LineCounts`
- `scan_escape_hatches(files, list_version) -> list[Occurrence]`; `coverage_check(analyzed, units, escape_spans) -> list[Occurrence]|Incomplete`
- `entry_point_results(goals, call_graph, translation) -> EntryPointResults|NotAvailable`
- `derive_effort(task, tool, participant, records) -> EffortProxies`

**Results_Store service.** The single writer (DD5). Exposes an authenticated append API, correction (Data_Steward only), and read; enforces unique ids, rejects modify/delete (logging to Audit_Log with the authenticated requester), maintains the record hash chain and the signed chain-head checkpoints, verifies the chain on an interval, holds the Scheduler's live job queue as a separate mutable table outside the hash chain (with every transition appended as a `JobEvent` record; on restart the service checks each job's queue state against its newest `JobEvent`), and returns read-identical field values across restarts (Requirement 34).
- `append(auth, record) -> record_id`; `get(record_id) -> record + correction_chain`
- `correct(steward_auth, target_id, content, reason) -> correction_id`; `verify_chain() -> IntegrityReport`
- `checkpoint() -> SignedChainHead`

**Artifact_Archive.** Content-addressed blob store (DD6); links entries to one Run_Record through the service, dedups by hash, compresses SMT-LIB, verifies hash on retrieval, retains through publication + 5 years, and emits the publication package (Requirement 35).
- `store(run_id, kind, bytes) -> artifact_entry`; `fetch(run_id) -> list[artifact_entry]`; `verify(entry) -> ok | IntegrityError`

**Protocol_Gate.** Evaluates a Run_Record against specification-freeze (per-element), Test_Vector, environment/settings, Escape_Hatch, and incompleteness checks, and appends a Gate_Decision only when the outcome differs from the latest one (Requirements 20–26, 28). Deterministic given its recorded inputs (Requirement 26 criterion 4). Records Reference_Solution_Versions at Work_Period end (Requirement 26 criteria 19–20), which asks the Scheduler to fan out derived runs. Handles all re-evaluation triggers (Requirement 26 criterion 15, Decision 140).
- `evaluate(run_id) -> GateDecision | NotGated | None`; `reevaluate(trigger, scope) -> list[GateDecision]`
- `record_reference_solution(work_period) -> ReferenceSolutionVersion | None`

**Reproducer.** Re-runs a recorded run from recorded inputs. It performs the scored hardware-manifest check but may continue off-class; functional comparisons remain valid while timing is explicitly noncomparable unless the controller, guest, allocation, cgroup, cpuset, platform, and image identities exactly match the original approved manifest. It stores a Reproduction_Run and comparison record; Reproduction_Runs remain Not_Gated (Decision 197).
- `reproduce(run_id) -> (ReproRunRecord, ComparisonRecord) | CannotReproduce`

**Report_Generator.** Produces Track_Reports and CSV/JSON exports from Eligible ordinary-profile Run_Records and derived records, with distributions, the pre-registered primary analysis (mixed-effects/GLMM, fitted by lme4 through `Rscript`; DD1) and secondary paired tests, effect sizes, Holm correction, sensitivity tables, pilot exclusion, and determinism (Requirements 36–38). Development-profile records never enter these selections. A separate `development_confirmation_report()` lists their functional outcomes, provenance, artifact references, and retained timings labelled `development-noncomparable`; it is distinct from both Track_Reports and the pilot report. Pins one Metric_Collector version per report (Requirement 40 criterion 10).
- `track_report(track, metric_collector_version) -> Report`; `development_confirmation_report() -> Report`; `export(view, filters) -> (csv_files, json_file)`

**Participant_Environment proxy.** A thin remote shim that forces every Tool call through the Runner inside the pinned image (Requirement 9 criterion 2, Decision 67). It holds a per-Participant token whose only Results_Store capability is appending Invocation_Records and commits; it cannot write any other record type and cannot reach another Participant's Solution repository. Work done elsewhere is detected and recorded as a Protocol_Deviation (Decision 96/105).

**Mutation engine.** Generates Source_Mutations (scope-aware identifier renaming, dependency-respecting declaration reordering), Query_Mutations (symbol renaming, assertion shuffling, solver seed change), and Solver_Version_Changes, deterministically from recorded parameters, and stores mutated sources/queries in the Artifact_Archive (Requirements 27–28). Renaming and reordering use the parser/resolver of DD10. Generation draws only legal renamings and legal orders, so it never produces a mutant that breaks a language rule; a Solution with nothing to rename or reorder yields "Mutation not run" (Requirement 27 criterion 18). Discarding happens later, in the Runner, only on a compile or Test_Vector failure (Requirement 28 criterion 3).
- `mutate_source(ref_solution, kind, seed) -> MutatedSources | MutationNotRun(reason)`; `mutate_query(base_queries, kind, params) -> MutatedQueries`

**Change-Request applier.** Applies a Change_Request's Tool-specific patch to the correct starting Solution_Version, starts the Repair Work_Period, enforces sign-off and ordering preconditions, and tags restarted applications (Requirement 30). It enqueues the Pre_Repair_Verification_Run at the top Scheduler priority and opens the Repair in the Participant_Environment only after that run has ended, so no Repair invocation or commit can precede it (Requirement 31 criterion 1).
- `apply_change_request(solution, cr, corpus_commit) -> AppliedCR | Refusal`

**Performance harness.** Builds Performance_Configurations with declared flags, runs each repetition as one process launch of the Test_Driver (untimed in-process warm-up iterations, then one timed repetition), runs the declared untimed warm-up launches of every Performance_Run at the start of the batch, interleaves the timed launches of all Performance_Runs of the batch in the declared scheme order, pins every launch to the declared core set via cgroup v2 cpusets, and enforces per-repetition limits and output-checksum checks (Requirements 32–33; Performance_Batch algorithm).
- `run_performance_batch(ref_solution) -> list[RunRecord]`

### Capacity model

The experiment's run count and host-hours follow from the provisional Decision values; the arithmetic below is held in configuration and recomputed from the pilot. It exists so the study can size the measurement fleet and so the Scheduler's backpressure thresholds are grounded.

Let the main study have, per the provisional Decisions: Novice participants `P_n = 16` (Decision 1) plus experts `P_e ≈ 2` per Tool; Tasks roughly `T ≈ 20..30` in Track 1 plus `4..6` each in Tracks 2 and 3, `2..3` in Track 4, `3..4` in Track 7 (Decision 45), say `T ≈ 45` distinct Tasks; two Tools. Each novice does each assigned Task in one Tool only (Decision 3); experts work one Tool. Reference_Solution_Versions `R` equal the number of (Participant, Task, Tool, Property_Level) Solutions that reach a fully verified Eligible commit — bounded above by the number of Solutions attempted.

Scored verification load per Solution Work_Period is dominated by the per-commit runs: each commit is one Primary_Condition Verification_Run, each SPARK Task commit adds a paired Z3_Only re-run (Requirement 7 criterion 3), and each commit adds one Test_Vector execution (Requirement 10 criterion 1). With a provisional mean of `c ≈ 20` commits per Solution and `S` Solutions, scored runs ≈ `S · c · (1 + f_spark + 1)` where `f_spark` is the SPARK share.

Derived load per Reference_Solution_Version:
- **Stability (Track 5).** Source_Mutations: `k_src = 2 kinds × 5 per kind = 10` (Decision 142). Query_Mutations: for each saved query, `3 kinds`; symbol-rename and assertion-shuffle run `10 per kind per query` and seed-change runs `10 seeds per query` (Decisions 141–142), but the requirement batches one Mutated_Run per kind over **all** saved queries of the base run (Requirement 27 criterion 5), so query-level Mutated_Runs ≈ `(10 + 10 + 10)` per base run plus one default-seed re-run (Requirement 27 criterion 17). Solver_Version_Change: `2 alternates × |Solver set|` (Decision 143). So mutated runs per Track 5 Solution ≈ `10 + 31 + 2·|solvers|`.
- **Performance (Tracks 1–4, and expressible Track 7).** Per Performance_Batch: launches = `configurations × inputs × (warm-ups + N)`, where one launch is one warm-up or timed repetition (Performance_Batch algorithm). `configurations` = the 2 Tool configurations of Requirement 32 criterion 4 plus one Unverified_Baseline per baseline language (C for every Track, plus Rust for Tracks 1–3; Decision 175), so 3–4; `inputs` up to 3 sizes (Requirement 1 criterion 4); `N = 30`, `warm-ups = 5` (Decision 176). So `4 × 3 × 35 = 420` launches for a Track 1–3 batch and `3 × 3 × 35 = 315` otherwise; the timed repetition inside each launch lasts at least about 100 ms (Decision 176).
- **Maintenance (Track 6).** Per selected Task and Solution: `|Change_Request_Series|` Pre_Repair_Verification_Runs plus the Repair Work_Period commits (same per-commit cost as above).

VM-hours: multiply the run counts by the per-run assumptions held in configuration and divide by one approved scored VM. Exactly one timed measurement job runs in the VM at a time, and a Performance_Batch reserves the VM, so VM-hours are additive. The controller may do non-scientific orchestration concurrently only within the declared low-load threshold. The pilot measures commit counts, ARM64 guest run times, VM/container startup, thermal-policy refusals, mutation discard rates, and reference-solution counts, then replaces every provisional term and sets Scheduler backpressure. Capacity planning also reserves time for cooling or load-policy pauses; it does not assume bare-metal x86 throughput.

#### Worked example (provisional; to be replaced by pilot measurements)

Every number in this example is a labelled assumption, not a measurement.

- **A1 Participants.** 16 novices (Decision 1) and 4 experts, 2 per Tool (the Decision 1 minimum).
- **A2 Tasks per person.** Each novice attempts 8 Tasks: two matched Task sets of 4, one set per Tool (Decision 3). Each expert attempts 12 Tasks in their own Tool. So `S = 16 × 8 + 4 × 12 = 176` Solutions, 88 per Tool. A Track 3 Task counts as one Solution here, although it has one Solution per Property_Level (Decision 54).
- **A3 Track mix.** 28 / 5 / 5 / 3 / 4 Tasks in Tracks 1 / 2 / 3 / 4 / 7 (`T = 45`, inside the Decision 45 ranges). Solutions spread across Tracks in proportion to Task counts.
- **A4 Commits.** `c = 20` commits per Solution, so 3,520 commits, 1,760 of them SPARK.
- **A5 Run times.** `t_v = 5 min` per Verification_Run, `t_z = 5 min` per Z3_Only re-run, `t_tv = 1 min` per Test_Vector execution.
- **A6 Reference_Solution_Versions.** 50% of Solutions reach one, so `R = 88` (44 per Tool).
- **A7 Query archiving.** Reduced scope, so every Reference_Solution_Version gets one archiving Verification_Run (Requirement 35 criterion 4).
- **A8 Track 5 share.** Decision 47: every fully verified Task in Tracks 1–3; Track 4 is left out ("if the budget allows" taken as no). That is `38/45` of `R`, about 74 Solutions, 37 per Tool.
- **A9 Mutations.** Per Track 5 Solution: 10 Source_Mutations, 30 Query_Mutations, 1 default-seed re-run, and 2 Solver_Version_Change runs per Solver (3 SPARK Solvers, 1 Verus Solver), so 47 runs for SPARK and 43 for Verus. Each Mutated_Run takes `t_v`, including the compile and Test_Vector step of a Source_Mutation. No discards.
- **A10 Performance.** Every Reference_Solution_Version gets a batch (all Track 7 Tasks assumed expressible in both Tools): 74 batches with 4 configurations for Tracks 1–3 and 14 batches with 3 configurations for Tracks 4 and 7. 3 Performance_Inputs per Task, 5 warm-up and 30 timed launches per Performance_Run (Decision 176), 0.5 s per launch including process start-up, and 1 min per configuration build.
- **A11 Maintenance.** Track 6 is 2 Tasks from each of Tracks 1–4 (Decision 47), so 8 Tasks with 3 Change_Requests each. With `R/T` ≈ 2 Reference_Solution_Versions per Task, that is 16 Solutions and 48 Change_Request applications. Each Repair has 5 commits. The extra Verification_Runs of Requirement 31 criterion 12 (restarts) are left out.
- **A12 Calendar.** 12 weeks × 7 days × 20 h/day = 1,680 available scored-VM hours, before thermal/load-policy pauses. No reproductions run in the scored VM during the main study.

| Job kind | Count | Runs | Time per run | VM-hours |
|---|---|---:|---:|---:|
| Primary Verification_Run, Task commits | 176 × 20 | 3,520 | 5 min | 293.3 |
| Z3_Only re-run, SPARK Task commits | 88 × 20 | 1,760 | 5 min | 146.7 |
| Test_Vector execution, Task commits | 3,520 | 3,520 | 1 min | 58.7 |
| Query-archiving Verification_Run | 88 | 88 | 5 min | 7.3 |
| Mutated_Runs (Track 5) | 37 × 47 + 37 × 43 | 3,330 | 5 min | 277.5 |
| Performance launches | 74 × 420 + 14 × 315 | 35,490 launches (1,014 Performance_Runs, 88 batches) | 0.5 s | 4.9 |
| Performance_Configuration builds | 74 × 4 + 14 × 3 | 338 builds | 1 min | 5.6 |
| Pre_Repair_Verification_Run | 16 × 3 | 48 | 5 min | 4.0 |
| Primary Verification_Run, Repair commits | 48 × 5 | 240 | 5 min | 20.0 |
| Test_Vector execution, Pre_Repair and Repair versions | 48 + 240 | 288 | 1 min | 4.8 |
| **Total** | | 12,794 runs + 1,014 Performance_Runs | | **≈ 823** |

Under A1–A4 and A6–A11 the load is linear in the run times: VM-hours = `(7,226·t_v + 1,760·t_z + 3,808·t_tv) / 60 + 10.6`, with times in minutes. With A5 this gives about 823 VM-hours, so one scored VM covers the A12 calendar at about 49% mean utilization before thermal/load pauses. If `t_v = t_z = 15 min`, the total is about 2,320 VM-hours and the study needs a longer calendar or a second separately approved controller/guest identity whose results are reported as a distinct Hardware_Class unless the analysis plan permits pooling exact-equivalent classes. About 61% of the load is per-commit work, so peak commit rates set queue depth and backpressure.

### Single-write Run_Record assembly

The assembly sequence makes "written once, after collection and archiving" (Decision 200) concrete and is the backbone of the design:

```mermaid
sequenceDiagram
  participant Sc as Scheduler
  participant R as Runner
  participant T as Tool adapter
  participant MC as Metric_Collector
  participant AA as Artifact_Archive
  participant RS as Results_Store service
  participant G as Protocol_Gate
  Sc->>R: dispatch job (scored VM reserved; one timed job at a time)
  R->>R: preconditions (image, hardware, clean commit, network off) else refuse→Refusal_Log
  R->>R: assign Run_Record id, start timestamp, Study_Phase
  R->>T: invoke Tool in clean objdir, --network=none, declared settings + core count
  T-->>R: raw stdout/stderr, exit status, artifact paths, timing files
  R->>R: termination cause, exit-status class, end timestamp
  R->>AA: store Raw_Artifacts (content-addressed); report missing kinds
  R->>MC: collect metrics from archived inputs
  MC-->>R: metrics + Incompleteness_Markers (incl. artifact-incomplete)
  R->>R: assemble applied values + collected values into one record (JCS, integer-ms)
  R->>RS: append Run_Record (single authenticated append)
  RS-->>G: notify
  G->>G: evaluate (defer Verification_Run until TV execution gated)
  G->>RS: append Gate_Decision (if changed)
```

Two consequences are designed in. First, every Incompleteness_Marker, including artifact-incomplete, is known before the append because archiving precedes assembly (Requirement 35 criterion 7, Decision 209); a stored Run_Record is never edited to add a marker. Second, a Runner crash before the append leaves no Run_Record; on restart the Runner reconstructs and appends it with end timestamp "not available" and termination cause Runner interruption (Requirement 8 criterion 9), so there are no silent gaps and no partial records. A second Run_Record for a run that already has one is rejected by the service and logged (Requirement 34 criterion 11, Decision 207).

## Components and Interfaces

The per-component responsibilities and interface signatures are given under Architecture → "Responsibilities and interfaces" above. This section states the rules that cut across those interfaces.

### Cross-cutting rules

- **Applied vs collected (Decision 81).** The Runner owns applied values (Prover_Settings it read and passed, Solution_Version commit, Build_File hashes, Condition, Solver set, limits, core count, Study_Phase). The Metric_Collector owns observed values (Tool/Solver/compiler versions queried from the executables, metrics, markers, call-graph version). The Runner assembles both into the one record. This split is what makes Requirement 6 criterion 4 (effective settings from the Tool) and Requirement 16 criterion 1 (versions from the executable, not configuration) checkable.
- **Reads are commit-pinned.** Every value that could drift (Prover_Settings, Solver sets, Line_Classification_Rules, Escape_Hatch_List, Goal_Category map, check-kind→category map, flags, limits, the confirmations block) is read from the Corpus/Harness_Configuration commit recorded in the run, so reproduction and re-derivation read exactly what the run read.
- **Single writer.** No component writes the Results_Store or Artifact_Archive except through the service API with its own authenticated capability (DD5); "append-only" and the chain are enforced there, not by convention.
- **Refusals are not runs.** Any precondition failure yields a Refusal_Log entry, not a Run_Record or Invocation_Record, and does not count as effort (Requirement 8 criterion 14, Requirement 9 criterion 7, Decision 88).

## Data Models

Records are stored by the Results_Store service as canonical-JSON (JCS, DD9) payloads with store-level columns for indexing. Every record carries: `record_id` (UUIDv7, DD7), `record_type`, `created_at` (integer ms epoch), `record_hash` (SHA-256 over JCS content), and `prev_hash` (the `record_hash` of the previously appended record), which together form the hash chain (Requirement 34 criterion 12). All times are integer milliseconds (microseconds where noted); all derived statistics are decimal strings (DD9). Field names below are logical; `→` marks a reference to another record or commit.

### Corpus layout on disk (Task definitions)

The Corpus is files under `corpus/` in the repository (DD4). A Task is a directory keyed by Task identifier; each accepted version is an immutable repo state tagged with a version identifier (Requirement 1 criteria 15, 27–28). The Neutral_Specification and each Translation are separate files so each is retrievable without the others (Requirement 1 criterion 8).

```
corpus/
  tasks/<task_id>/
    task.toml                      # metadata: track; property_levels; integer_semantics;
                                   #   track5_selected, track6_selected (Req 2);
                                   #   source_collection, original_tool, port (Req 2);
                                   #   topic coverage (Req 3.16); frame_condition_opt_in (Req 1.2);
                                   #   track4 realism: source_url, licence, basis (Req 3.13)
    neutral_spec/                  # Neutral_Specification parts (hashed: Req 1.29)
    translations/
      spark[/<property_level>]/    # SPARK_Translation (one per Property_Level for Track 3; Dec 54)
      verus[/<property_level>]/    # Verus_Translation
    starting_code/{spark,verus}/   # Track 4 unannotated component (Req 3.10); KLOC basis (Dec 55)
    prover_settings/<tool>/<condition>.toml   # Prover_Settings stay in Corpus (Dec 70); explicit (Req 1.11)
    build_files/<tool>/            # participant-immutable (Dec 78); hashed (Req 6.6)
      spark/gnat.adc               # Global_Configuration_Pragmas: pragma SPARK_Mode (On); (Req 1.12)
      spark/<proj>.gpr             # GNAT project analyzed with -U (all units) (Req 1.13)
      verus/Cargo.toml, .cargo/config.toml   # vendored source replacement (Req 1.14; offline)
    vendor/<tool>/                 # vendored crates / Ada deps referenced only by Build_Files (Req 1.14, 5.15)
    test_drivers/<tool|baseline>/  # participant-immutable; content hash (Dec 61)
    test_vectors/*.io              # language-neutral I/O: ints decimal, bytes hex (Req 1.10)
    performance_inputs/*.perf      # declared separately (Dec 177); sizes if size-dependent (Req 1.4)
    stress_tests/*.toml            # Track 7: invariants + schedule count (Req 1.6)
    in_source_limit_caps.toml      # per kind/Tool caps (Req 1.2 / Dec 78)
    escape_hatch_policy.toml       # per Tool: forbid-all or permitted kinds + optional max (Dec 36/43)
  baselines/<task_id>/{c,rust}/    # Unverified_Baseline per declared baseline language; revision id (Req 1.3)
  change_requests/<task_id>/<nnn>/ # Change_Request_Series (Req 30): per Tool patch; changed spec/translations;
                                   #   added Test_Vectors; Reference_Repaired_Version per Tool
config/                            # Harness_Configuration (below), separate top-level dir (Dec 70)
```

The SPARK Build_Files apply `pragma SPARK_Mode (On)` to every project unit as a `Global_Configuration_Pragmas` file (`gnat.adc`) referenced by the `.gpr` (Requirement 1 criterion 12), and GNATprove is invoked on all project units (`-U`; Requirement 1 criterion 13, Tool Adapters C). Build_Files reference only dependencies in the pinned image or in `vendor/`; the Cargo project uses a `.cargo/config.toml` source replacement over `cargo vendor` output (Offline algorithm). Task metadata validation ranges and enumerations are read from the Harness_Configuration so Requirement 1 criteria 19–25 and Requirement 2 criteria 8–12 are configuration-driven.

### Harness_Configuration

A versioned tree under `config/`, approved as a unit into the Approved_Configuration_Log. It holds: the active image-lock file and hash; one approved Scored_Hardware_Identity_Manifest reference and content hash; the Apple Silicon controller expectations (Mac model/SoC, host architecture, macOS version/build, AC-power requirement, power mode, thermal/load policy); the Podman/libkrun guest expectations (client/server/provider versions, VM and guest identities, kernel/OS/architecture, virtualization mode, CPU/RAM allocation, cgroup version, rootful or confirmed delegated-cgroup mode, and fixed cpusets); native `linux/arm64` as the scored OCI platform; the pinned Verification_Run cpuset, one performance core, and Track 7 multi-core cpuset; and all Solver, mapping, line, escape-hatch, run-limit, Study_Phase, counterbalancing, mutation, performance, analysis, artifact, and confirmation configuration described elsewhere in this design. Frequency-governor and SMT expectations are explicit `not applicable` values for Apple Silicon. The manifest is generated from strict controller and guest probes, reviewed, content-hashed, and approved before an ordinary run can start.

The **image-lock configuration** makes `config/images.toml` active rather than an orphaned file. `config/harness.toml` names that file and records its SHA-256; loading configuration validates both the reference and the lock schema. The lock key is `(Execution_Profile, Tool, image_role, OCI platform)`. Development and scored locks are separate records even when both target `linux/arm64`; alternate-Solver entries are per Tool. Every scored entry must be an independently built native `linux/arm64` closure and records the selected platform-manifest digest, optional index digest, local image ID as a non-execution diagnostic, base-image platform-manifest digest, input-closure hash, observed versions, and platform. The build command requires `profile` and `--platform`; raw OCI descriptors derive manifest identity, and no missing manifest may fall back to a local config image ID. A development build cannot overwrite a scored lock. Tasks 24–26 select only scored native `linux/arm64` entries and also require the approved hardware manifest.

The **pre-registered analysis plan** declares, per metric: the primary model (a mixed-effects model with crossed random effects for Participant and Task and Tool as a fixed effect, fitted with lme4 `lmer`; a logit-link GLMM fitted with `glmer` for binary outcomes; DD1) and the secondary paired test; for McNemar, the single binary per Task per Tool (for example "verified by the majority of Participants" or "verified by at least one Participant"); the Wilcoxon per-Task aggregation (median for continuous, proportion for binary across Participants); the effect-size estimator (Cliff's delta or Hodges–Lehmann); the bootstrap confidence level and resample count; and the Holm family (Statistics algorithm; Requirement 37 criteria 18–22).

### Run_Record (all run kinds)

One schema with a `run_kind` discriminator and per-kind fields recorded `not applicable` when they do not apply (Requirement 8 criterion 2). `Execution_Profile` and `Timing_Comparability` are never inferred from a short Hardware_ID. Ordinary records require the approved manifest reference plus every controller, guest, power, thermal/load, allocation, cgroup, cpuset, platform, and image observation of Requirement 8 criterion 21; exact match is required for benchmark comparability. Development records require their separate provenance and always remain `development-noncomparable`. An absent or contradictory required value sets environment-incomplete and makes the gate invalid.

The validated image-lock model is `ImageLockSet { schema_version, locks[] }`, where each `ImageLock` holds `execution_profile`, `tool`, `image_role`, `platform`, `platform_manifest_digest`, optional `index_digest`, `local_image_id_non_execution`, `base_platform_manifest_digest`, `input_closure_hash`, observed versions, and an immutable image reference. The composite key is unique. A schema rule rejects `local_image_id_non_execution == platform_manifest_digest` unless independent raw-descriptor evidence proves they happen to have equal bytes; no code path substitutes one for the other.

The scored hardware model is `ScoredHardwareIdentityManifest { schema_version, manifest_id, controller, podman, guest, allocation, cgroup, cpusets, power_thermal_load_policy, oci_platform="linux/arm64", reviewed_by[], content_hash }`. `controller` identifies the Mac model/SoC, architecture, and macOS version/build. `podman` identifies client/server and provider/libkrun versions. `guest` identifies the VM, machine-id, kernel, OS, architecture, and virtualization/emulation mode. `allocation` fixes CPU count and RAM. `cgroup` fixes version and rootful/delegated mode. `cpusets` fixes Verification_Run, single-core performance, and Track 7 sets. Approval canonicalizes the manifest, computes SHA-256, requires researcher review, and records the approved reference in Harness_Configuration. Run startup compares observed values to the approved manifest field by field and fails closed.

```
RunRecord {
  record_id, record_type="run_record", created_at, record_hash, prev_hash
  run_record_id                      # = record_id, assigned at run start (Req 8.2)
  run_kind                           # verification | test_vector | mutated | performance | reproduction
  execution_profile                   # ordinary | development_confirmation (Req 8.2)
  timing_comparability                # benchmark-comparable | development-noncomparable
  hardware_manifest{manifest_id, content_hash, review_ids[]} | n/a
  controller{mac_model, soc, architecture, macos_version, macos_build,
             ac_power, power_mode, thermal_state, load_observation,
             frequency_governor:not_applicable, smt:not_applicable}
  worker{podman_client_version, podman_server_version, provider, provider_version,
         vm_id, guest_machine_id, guest_kernel, guest_os, guest_architecture,
         virtualization_mode, emulation_mode, allocated_cpu_count, allocated_memory_bytes,
         cgroup_version, cgroup_mode, fixed_cpuset, measurement_job_exclusive}
  oci_platform_identity{platform, platform_manifest_digest, index_digest|n/a,
         local_image_id_non_execution, base_platform_manifest_digest, input_closure_hash,
         observed_versions{tool?, compilers{}, parsers{}, solvers{}, baselines{}, r_lme4?}}
  task_id, task_version
  tool                               # spark | verus | n/a (baseline-only test vectors)
  property_level                     # aorte | functional | n/a (Track 3 per-level Solution; Dec 54)
  solution_version_commit            # → Solution repo commit; n/a for baseline runs
  unverified_baseline_revision       # for baseline runs
  participant_id                     # anonymized; n/a when no owner
  study_phase                        # pilot | main (Req 8.15–18, Dec 230)
  single_tool                        # bool: Track 7 single-Tool tag (Req 4.10)
  condition                          # primary | z3_only | n/a (perf, test_vector; Dec 90)
  referenced_run_record              # → base/original/verification run (Req 8.2)
  run_level_wall_clock_limit
  network_disabled_confirmed         # bool: isolation verified before first process (Req 5.16–17)
  core_count | core_set              # fixed guest cpuset applied through cgroup v2 (Req 6.7 / Req 32.13–14)
  start_timestamp, end_timestamp     # end = "not available" after Runner crash (Req 8.9)
  termination_cause                  # completed | wall_clock_exceeded | abnormal | runner_interruption (Req 8.3)
  abnormal_detail                    # signal or exit status (Req 8.8)
  tool_exit_status, exit_status_class# success | unproved | error, from cfg map (Req 8.7)
  goal_results_state                 # has_results | no_results | partial (Req 8.10–11)
  # applied values (Runner):
  applied_prover_settings, solver_set, build_file_hashes{file:hash}
  # observed values (Metric_Collector):
  tool_version, compiler_versions{}, solver_versions{}, container_image_digest, hardware_id
  corpus_commit, corpus_tree_hash, config_commit, config_tree_hash, harness_version   # Req 16
  # metrics:
  proof_goals[ ProofGoalRecord ], goal_outcome_counts{proved,unproved,error,timeout,unmapped}
  total_proof_goals                  # invariant: = sum of counts (Req 11.14)
  task_outcome                       # fully|partially|not_verified|unset (Req 11.15–19)
  goal_status_mapping_version, goal_category_version, check_kind_category_map_version
  category_counts{(category,outcome): n}      # Req 12
  within_tool_units{reported, fully_proved}   # SPARK subprograms (Req 11.20) / Verus functions (Req 11.21)
  entry_points{ declared, fully_proved, per_entry[ {qualified_name, fully_proved} ],
                call_graph_version } | not_available{reasons[]}   # Req 11.22–24, 27
  times{wall_clock_ms, container_startup_ms, total_cpu_ms, solver_cpu_ms|na,
        per_solver_reported_ms{}, cpu_accounting_method, guest_cgroup_id, fixed_cpuset, cores}   # Req 13
  line_counts{total, by_category{5}, tokens_by_category, added_by_category}, line_rules_version # Req 14
  escape_hatch_occurrences[ Occurrence ], escape_hatch_counts{kind:n}, escape_hatch_list_version,
  coverage_check{result: performed|not_performed(cause)|incomplete(units[]) }           # Req 15
  in_source_limits[ {kind,value,file,line,exceeds_cap} ]
  test_vector_results[ {vector_id, outcome: pass|fail|not_run, observed_output?, termination_cause?,
                        flaky: bool} ],
  stress_test_results[ {stress_id, outcome, per_invariant[], schedule_seeds[], failing[] } ],
  compile_output_ref                 # → artifact entry (compiler output; Req 10.14)
  track4{annotation_lines_per_kloc, per_category_per_kloc{}, runtime_check{total,proved,partial,unidentified},
         initialization{total,proved}, annotation_line_config_version}  # Req 18
  mutation{family, kind, params, base_run→, semantics_preserving|discarded(reason), passed|failed,
           excluded_solvers_per_goal{}, rename_map?|permutation?, discard_rate}          # Req 27–29
  performance{config, perf_input, N, warmup_launches, inproc_warmup_iterations, inner_loop_count,
              scheme{id, seed}, per_rep[ {batch_position, wall_us, cpu_us, outcome} ],  # one entry per timed launch
              median{}, spread{}, ratios{}, flags, core_set}   # Req 32–33
  incompleteness_markers[ outcome|timing|line_count|escape_hatch|environment|artifact(+kinds) ]
  metric_collector_version           # Req 40.3
  change_request{cr_id, position, cr_series_corpus_version, applied_to_version, restarted} # Pre_Repair runs
}
ProofGoalRecord { tool, file, line, enclosing_unit, check_kind, position_ordinal,
                  goal_category, goal_outcome|unmapped_status }
                  # enclosing_unit: a subprogram/function, or an implicit elaboration / module-level
                  #   node for a goal outside every subprogram (Entry_Point algorithm)
Occurrence { kind, file, line, enclosing_unit, span_first_line?, span_last_line? }
```

Proof_Goal identity across runs of the same Solution_Version is `(tool, file, enclosing unit, check_kind, position_ordinal)` — **without** the line number (Requirement 11 criterion 7, Decision 110); the Reproducer adds the line number (criterion 8). Across a Change_Request, goals are matched by patch-line mapping, not identity (Goal-matching algorithm; Requirement 11 criteria 9–12). The Escape_Hatch occurrence identity in gate reasons is `(kind, enclosing unit)` with file/line as location detail; for the unanalyzed-unit and code-outside-`verus!` kinds the line is the unit's first line (Requirement 24 criterion 8).

### Invocation_Record

```
InvocationRecord { record_id, type="invocation", hash-chain fields,
  participant_id, task_id, task_version, tool, condition, study_phase,     # study_phase: Req 9.13
  start_timestamp, end_timestamp, termination_cause,          # incl. invocation_limit_exceeded (Req 9.5)
  checked_source_hash,                                          # content hash of files the Tool checked (Req 9.8)
  task_outcome|not_available, tool_exit_status,                # Req 9.8–9
  wall_clock_ms,                                               # only time measure (Req 13.9)
  output_summary }                                             # bounded length (Req 9.8); only stored output (Req 9.10)
```

No Raw_Artifacts are archived for invocations (Requirement 9 criterion 10, Decision 95).

### Enrollment, Task_Start_Event, Work_Period, Refusal, Change-Request application, Scheduler job and JobEvent

```
EnrollmentRecord { type, hash-chain, anonymized_id, arm,                       # Req 25.1–2
  tool_assignment[], task_assignment{tool:[task_id]}, task_order[], enrollment_timestamp,
  scheme{version, entry_index, cell, order_index, tool_order[], task_set_pair_id}
    | expert_random_seed }                                                     # Req 25.3,11
TaskStartEvent { type, hash-chain, participant_id, task_id, tool, timestamp }  # Req 9.1, Dec 11/100
WorkPeriodEnd { type, hash-chain, participant_id, task_id, tool, is_repair, cr_id?,
  end_time, cause(declared_done|budget_expired|gave_up|withdrew) }             # Req 17.13, Dec 102
RefusalEntry { type, hash-chain, request{kind, participant_id?, task_id?, tool?, condition?},
  refusal_time, reasons[] }                                                    # Req 8.14, 9.7, Dec 88
ChangeRequestApplication { type, hash-chain, cr_id, position, cr_series_corpus_version,
  applied_to_version, produced_version, application_timestamp, restarted }     # Req 30.10, 30.13
SchedulerJob {                    # LIVE QUEUE ROW: mutable operational state in the service's queue table;
                                  #   NOT a Results_Store record, NOT in the hash chain (Scheduling algorithm)
  job_id, job_kind, priority, timed(bool), host_affinity|none, exclusive(bool),
  references{run_to_perform?, base_run?, reference_solution?, change_request?}, depends_on[job_id],
  enqueued_at, state(pending|reserved|running|done|abandoned), reserved_host?,
  retries_allowed, retries_used }
JobEvent { type, hash-chain, job_id, job_kind, priority,                       # immutable audit record
  event(enqueued|reserved|started|finished|abandoned), host?, time,          #   of one job transition
  produced{run_record→ | refusal→ | change_request_application→}?, reason? } #   (finished / abandoned)
```

`SchedulerJob` is the only mutable structure in the service: the Scheduler updates a job's `state` in place, and each update appends one `JobEvent`, so the newest `JobEvent` of a job always states its queue state and the full transition history is in the hash chain. `WorkPeriodEnd` is the event that lets the Gate record a Reference_Solution_Version (Requirement 26 criteria 19–20) and that bounds Effort_Proxies (Requirement 17). `EnrollmentRecord` carries the scheme entry so the balance check (Requirement 25 criterion 13) and the counterbalancing deviation (criterion 4) are checkable from records alone.

### Manual_Records

```
ExpressibilityJudgment { type, hash-chain, task_id, neutral_spec_hash, tool,
  classification(expressible|partial|not_expressible), rationale(free text),
  reviewers[ {reviewer_id, classification} ]x2, omitted_clauses[]?,            # Req 19.1–2
  replaces→judgment_id?, date, field_definition_version }                     # Dec 129
EquivalenceSignOff { type, hash-chain, task_id, neutral_spec_hash, translation_hashes{tool:hash},
  integer_semantics, property_levels,
  reviewers[ {reviewer_id, agrees|dissents, respects_semantics_levels(yes|no)} ],   # Req 19.3–4
  single_tool_not_expressible_confirmation{reviewer_id}?,                           # Req 19.5
  date, field_definition_version, status(accepted|rejected|unaccepted), reasons[] } # Req 20.19–20
ParticipantRecord { type, hash-chain, anonymized_id, arm,
  prior_experience{years_programming, years_ada, years_rust, fm_tools[], hours_spark, hours_verus,
                   self_skill_spark(1-5), self_skill_verus(1-5), fm_background(none|course|research)}, # Req 19.8
  developer_status{spark:bool, verus:bool}, training_hours{spark,verus},
  training_materials_version, consent_form_version, field_definition_version,
  supersedes→participant_record_id?, locked(bool), amendment_reason? }             # Req 19.7,16–19
```

The identity→anonymized-ID mapping lives outside every Harness component (Requirement 19 criterion 15, Decision 9). The Reviewer_Registry (reviewer_id → Tool_Community) is researcher-held and read-only to the Harness.

### Gate_Decision, Protocol_Deviation, exclusion reasons

```
GateDecision { type, hash-chain, run_record→, eligible(bool),
  exclusion_reasons[ {class(invalid|unscored|flagged), code, detail{...}} ],   # Req 26.2–3
  checks{spec_freeze{compared_elements[ {qualified_name, kind, expected_hash, computed_hash|missing} ],
                     signoff_id, result},
         test_vector{checked, result, failing[]}, environment{...}, escape_hatch{...},
         incompleteness{markers, consequences}},
  inputs{corpus_version, config_commit, escape_hatch_list_version, line_rules_version,
         manual_record_ids[], correction_record_ids[], derived_record_ids[]} }   # Req 26.6
ProtocolDeviation { type, hash-chain, deviation_kind,
  references{participant_id?, task_id?, tool?, run_record?, invocation_record?, amendment?, researcher?, reason?},
  scope(applies_to_future_records_of_same_participant_task: bool) }              # Req 25.5,8
```

A Gate_Decision never modifies its Run_Record; marking a run invalid/unscored/flagged means recording an exclusion reason of that class here (Glossary). Eligibility is the newest Gate_Decision having no exclusion reason (Requirement 26 criterion 7); a Run_Record with no Gate_Decision is Not_Gated and never Eligible.

### Derived, correction, supersession, re-evaluation, comparison, audit records

```
DerivedMetricRecord { type, hash-chain, references_run→, kind,
  metric_collector_version | goal_status_mapping_version,                       # Req 11.26 / Req 40.8
  payload{re-derived outcomes/metrics/markers/entry_points} }
StabilityDerivedRecord { type, hash-chain, task_id, tool, mutation_family,
  stability_rate|na, passing, counted, per_goal_rates[], discarded_counts{kind:n},
  time_spread{median,iqr,min,max,n,censored,timeouts} }                         # Req 28.11, 29.8–14
RepairMetricRecord { type, hash-chain, cr_id, solution, broken_goals{broke[],added[],removed[]},
  repair_lines_by_category{added,deleted}, elapsed_repair_time, invocations[],
  changes_unfrozen_spec(bool), spec_changing(bool), restarted(bool), reached(bool) }  # Req 31
EffortProxyRecord { type, hash-chain, participant_id, task_id, tool, property_level?,
  first_fully_verified_commit→|not_reached, task_start_event→,
  invocations_counted, iterations|not_reached, calendar_time, active_time,
  post_verification_invocations[], work_period_end{time,cause}, metric_collector_version }  # Req 17
CorrectionRecord { type, hash-chain, supersedes→, content, reason, steward_name }   # Req 34.4
SupersessionRecord { type, hash-chain, earlier_run→, new_run→ }                      # Req 5.15
ReEvaluationRecord { type, hash-chain, researcher_name, reason, time, run_ids[] }    # Req 26.17
ComparisonRecord { type, hash-chain, repro_run→, original_run→, match_result, details }  # Req 39.14
AuditRecord { type, hash-chain, requester_name, target_id, operation(modify|delete|reject|rederive),
  time, detail }                                                                     # Req 34.3,8; Req 40.7
MutationNotRunRecord { type, hash-chain, task_id, tool, solution, mutation_kind, reason }  # Req 27.18
ApprovedConfigurationLogEntry { type, hash-chain, kind(corpus|config), version_id, commit,
  directory_tree_hash, current_from, current_to? }                                   # Dec 133
SignedChainHead { type, hash-chain, head_record_id, head_record_hash, signature, signer_key_id, time } # DD5
ReferenceSolutionVersion { type, hash-chain, participant_id, task_id, tool, property_level?,
  solution_version_commit|none, recorded_at, verification_run→ }                     # Req 26.19–20
```

### Hash chaining, references, and chain-head anchoring (the integrity spine)

```mermaid
flowchart LR
  R0["record n-1\nrecord_hash=H(n-1)"] -->|prev_hash| R1["record n\nJCS content + prev_hash → H(n)"]
  R1 -->|prev_hash| R2["record n+1"]
  R2 -. periodic .-> CP["SignedChainHead\nsign(H(n+1)) → Corpus tag + archive"]
  RR["Run_Record"] -. referenced by .-> GD["Gate_Decision"]
  RR -. referenced by .-> DR["Derived/Correction/Supersession"]
  RR -. referenced by .-> CR["Comparison (Reproduction)"]
  AA["Artifact entry\naddr = SHA-256(content)"] -. links to .-> RR
```

Four integrity mechanisms, all SHA-256 (DD7): the **record chain** (`record_hash` over JCS content, `prev_hash` linking appends; tamper-evident per Requirement 34 criteria 12–14); **chain-head anchoring** (a researcher-signed checkpoint of the head hash published outside the store, so recomputing the whole chain to hide an edit is detectable, DD5); **content addressing** in the Artifact_Archive (address = content hash; retrieval re-verifies, Requirement 35 criteria 6, 12–13); and **commit/tree hashes** from Git pinning the exact Corpus/config a run read (Requirement 16 criterion 4). References are by record id or commit hash and are never rewritten; "change" is always a new referencing record.

## Key Algorithms

Pseudocode is given where the precise rule matters for correctness. All reads of rules/mappings/settings are commit-pinned (Components cross-cutting rules). Times are integer milliseconds and statistics are decimal strings throughout (DD9).

### Specification elements, Element_Hash, and the freeze check (Req 1.16–17, 1.26, 1.29; Req 21; Req 28.7–13; Decisions 226 and 234)

The old "format the specification fragments, then hash" scheme is dropped (Decision 226): formatters cannot format extracted fragments, and the helper spec functions a Participant legitimately adds must not invalidate a run. The freeze works per Specification_Element, keyed by (qualified name, element kind), using the real parser of the Tool (DD10). Decision 234 adds a completeness rule: the element must contain every token that defines its semantics, including the full body or expression. A signature-only spec-function element is an extraction failure, not a valid hash input.

```
def spec_elements(files, tool, frame_opt_in, cfg):
    ast = parse(files, tool)                 # Libadalang (Ada) | verus_syn helper (Verus); DD10
    out = {}
    for item in ast.specification_elements:  # signature, contract, spec fn, predicate, type invariant
        qn   = qualified_name(item, tool)    # Ada: incl parameter-type profile (overloads);
                                             # Verus: module path + impl/trait context
        kind = element_kind(item)
        toks = complete_semantics_tokens(item, tool)
        # Verus spec fn/predicate: verification-relevant visibility/modifiers, name, generics,
        # parameter/result types, requires/ensures/decreases, and COMPLETE body/expression.
        # Verus type invariant: COMPLETE invariant expression.
        # SPARK expression fn/predicate/contract/type invariant: COMPLETE defining or contract
        # expression plus the signature/type information needed to interpret it.
        # Produce these tokens by walking parsed tokens/AST nodes, never source-text regexes.
        if not semantics_complete(item, toks):
            raise IncompleteSemantics(qn, kind, item.file)
        toks = canonicalize(toks, tool)       # drop comments + whitespace;
                                             # Ada: case-fold identifiers & reserved words, keep literals;
                                             # exclude SPARK Global/Depends unless frame_opt_in (Dec 25);
                                             # exclude proof annotations and In_Source_Limits;
                                             # omit NO other semantics-bearing token (Dec 226, 234)
        out[(qn, kind)] = sha256(canonical_serialization(toks))   # Element_Hash (Req 1.16)
    return out

def specification_hash(files, tool, frame_opt_in, cfg):          # Req 1.17
    elems = spec_elements(files, tool, frame_opt_in, cfg)
    entries = sorted((qn, kind, h) for (qn, kind), h in elems.items())
    return sha256(canonical_serialization(entries))
```

Concrete regression: for `spec fn one() -> int { 1 }` and `spec fn one() -> int { 2 }`, the complete canonical streams differ at the integer literal, so their Element_Hashes and enclosing Specification_Hashes differ. Adding `// explanation` or changing spaces and line breaks around `{ 1 }` leaves the canonical stream and both hashes unchanged. Equivalent SPARK regressions change the defining expression of an expression function or predicate from `1` to `2`; comments and whitespace remain hash-neutral.

The Corpus records `spec_elements` and the Specification_Hash of each Translation at acceptance (Requirement 1 criteria 16–17). If the parser cannot parse a Translation, cannot emit the complete semantics-bearing stream for an element, or cannot compute an Element_Hash, the Corpus rejects the Task and names the element, file, and parser or extraction error (Requirement 1 criterion 26). The Neutral_Specification keeps a plain content hash (Requirement 1 criterion 29).

The freeze check compares **frozen elements only**:

```
def freeze_check(run, frozen, solution_files):                  # Req 21.2,5–11,16–17
    try:
        sol = spec_elements(solution_files, run.tool, frozen.frame_opt_in, cfg)  # Req 21.2
    except (ParseError, IncompleteSemantics) as e:
        gate.invalid("spec elements could not be completely extracted/hashed",
                     elements=e.elements, files=e.files); return              # Req 21.16–17
    changed = []
    for (qn, kind), expected in frozen.elements.items():        # frozen set, not the whole Solution
        got = sol.get((qn, kind))
        if got is None:          changed.append((qn, kind, "missing", loc_in_translation(qn,kind)))
        elif got != expected:    changed.append((qn, kind, "changed", loc_in_solution(qn,kind)))
    # Specification_Elements the Participant ADDS (qn,kind not in frozen) are allowed and NOT compared (Req 21.11)
    if changed: gate.invalid("specification change", elements=changed)          # Req 21.7–8
    else:       gate.record("spec freeze passed", compared=frozen.elements)     # Req 21.10
```

For a Solution produced by or after a Neutral-Specification-changing Change_Request, the frozen set is the changed Translation's elements from the recorded Corpus commit (Requirement 21 criterion 6). For a Source_Mutation, the Gate first derives the expected element set by applying the recorded rename map or reorder permutation to the frozen Translation's elements and comparing those against the mutant (Requirement 28 criteria 7–9, 12–13; Mutation algorithm). Because comments and whitespace are dropped by the lexer and (for Ada) identifiers are case-folded, whitespace-only, comment-only, and Ada letter-case-only edits leave every Element_Hash unchanged, while any edit that changes the canonical token sequence of a frozen element changes its Element_Hash and fails the check (Properties 6, 7).

### Analysis-coverage check (Req 15.7–11, 15.19–20, 15.26; Req 24.10–11, 24.14; Decision 227)

Executable code the Tool never analyzed makes its result hold without proof, so it is an Escape_Hatch. The check runs only on Verification_Runs that completed with goal results (Requirement 15 criterion 7); otherwise it records "analysis-coverage check not performed" with the termination cause (Requirement 15 criterion 11), and the gate takes the unanalyzed-unit / code-outside-`verus!` counts as zero (Requirement 24 criterion 14).

```
def coverage_check(run, solution_files, analyzed, escape_spans):   # Req 15.7–11, 26
    if not (run.termination=="completed" and run.goal_results_state=="has_results"):
        record("coverage check not performed", cause=run.termination); return     # Req 15.11
    units = executable_units(solution_files, run.tool)   # from the parser (DD10):
        # SPARK: every subprogram BODY incl ghost subprograms and expression functions
        # Verus: every function with a body that is not a spec fn or proof fn, incl items
        #        outside every `verus!` macro (other than Corpus Test_Drivers/Build_Files)
    occ = []
    for u in units:
        if within_any(u, escape_spans):   continue        # inside a recorded Escape_Hatch span (Req 15.7)
        status = analyzed.unit_status(u.compilation_unit) # SPARK: per-unit status in gnatprove.out (UG 7.2.5);
                                                          #   Verus: always COMPLETE
        if status is INCOMPLETE_BECAUSE_OF_ERRORS:
            covered = False                               # unit analysis incomplete -> subprogram not covered
        elif status is UNKNOWN:
            covered = UNKNOWN
        else:
            covered = analyzed.reports_analyzed(u)        # Req 15.26: analyzed even if 0 goals attributed
        if covered is UNKNOWN:
            mark_escape_hatch_incomplete(u); continue     # Req 15.10 -> invalid (Req 24.10)
        if not covered:
            occ.append(Occurrence(kind=unanalyzed_kind(run.tool), file=u.file,
                       line=u.first_line, span_first=u.first_line, span_last=u.last_line,
                       enclosing_unit=u.name))            # Req 15.8–9 (its lines count as trusted, Req 14.9)
    return occ
```

`analyzed` is read per Tool. For SPARK it holds two facts per unit that `gnatprove.out` states and that the `.spark`/SARIF results cross-check: whether the analysis of the unit was incomplete because of errors, and which subprograms of the unit were analyzed ([How to View GNATprove Output, SPARK UG, 7.2.2 and 7.2.5](https://docs.adacore.com/spark2014-docs/html/ug/en/source/how_to_view_gnatprove_output.html); Tool Adapters A, M). GNATprove runs with `-k`, so a unit with an error does not stop the analysis of the other units (GNATprove invocation). A subprogram in a unit whose analysis was incomplete is not covered, even if it appears in the analyzed list, because the later analysis phases did not run on its unit; it is recorded as an unanalyzed-unit occurrence. A unit whose status cannot be read leaves its subprograms undetermined (escape-hatch-incomplete, Requirement 15 criterion 10). Experiment K decides whether a unit error gives GNATprove an exit status of class error; if it does, the run is an abnormal termination (Requirement 8 criterion 8) and the coverage check is not performed (Requirement 15 criterion 11). For Verus, `analyzed` comes from the per-function results of `--output-json` plus the set of items the parser finds outside every `verus!` invocation (Tool Adapters E). The SPARK Build_Files guarantee coverage of the intended set — `pragma SPARK_Mode (On)` as a `Global_Configuration_Pragmas` file and GNATprove invoked on all project units (`-U`; Requirement 1 criteria 12–13) — so an uncovered unit means a genuine gap (e.g. a `SPARK_Mode => Off` region, already captured as its own span). An unanalyzed-unit or code-outside-`verus!` occurrence is scored like any Escape_Hatch by the policy (Requirement 24), and its span lines are trusted-escape-hatch lines (Requirement 14 criterion 9, Property 35 guarantees no unit inside an existing span is reported).

### Entry_Point call graph and the fully-proved rule (Req 11.22–28; Req 38.3, 38.17; Decision 228)

The cross-Tool comparison unit is the Entry_Point, not every function (counting all functions makes the denominator depend on how many helper lemmas a Participant writes). The Metric_Collector extracts a call graph per Tool and attributes goals by enclosing unit.

```
def entry_point_results(run, solution, translation, cfg):       # Req 11.22–24,27
    if not (run.termination=="completed" and run.goal_results_state=="has_results"):
        return NOT_AVAILABLE("no goal results")                 # Req 11.24
    try:
        G = call_graph(solution, run.tool)      # node per subprogram/function of the Solution_Version,
    except ExtractError:                        #   edge u->v when u calls v OR uses v as a lemma,
        return NOT_AVAILABLE("call graph")      #   anywhere in u's declaration (incl contracts) or body
                                                #   (incl ghost code and `by`/proof blocks); no node outside
                                                #   the Solution_Version. Req 11.22
    add_implicit_nodes(G, solution, run.tool, cfg.confirmations)
        # SPARK: for each package P of the Solution_Version, nodes P'Elab_Spec and P'Elab_Body (GNAT's names
        #   for P's elaboration procedures), with edges to everything that elaboration calls: library-level
        #   object initializers and declarations of the spec / body, and the body's statement part.
        #   Incoming edges only for nesting: from the enclosing subprogram (package declared in a subprogram)
        #   or the enclosing elaboration node (package nested in a package). Library-level ones have none.
        # Verus: one module-level node per module, only where confirmation E records obligations outside
        #   every function; edges to whatever its items call.
    for g in run.goals:
        if g.enclosing_unit is a package P:   g.graph_node = P'Elab_Spec if g.file is P's spec else P'Elab_Body
        elif g.enclosing_unit is a module M:  g.graph_node = module_level(M)
        else:                                 g.graph_node = g.enclosing_unit
    if any(g.unmapped for g in run.goals):      return NOT_AVAILABLE("unmapped goal")        # Req 11.24
    if any(g.enclosing_unit is NA or g.graph_node not in G for g in run.goals):
        return NOT_AVAILABLE("goal not attributable to a graph node")                        # Req 11.24
    eps = translation.declared_entry_points()   # SPARK subprogram / Verus exec fn the Translation declares
    res = []
    for ep in eps:
        if ep not in G: res.append((ep, False)); continue        # Entry_Point not in Solution (Req 11.27)
        reach = {ep} | descendants(G, ep)                        # transitive closure of calls + lemma uses
        goals = [g for g in run.goals if g.graph_node in reach]
        res.append((ep, all(g.goal_outcome == PROVED for g in goals)))   # empty set ⇒ fully proved (Req 11.27)
    return EntryPointResults(declared=len(eps), fully_proved=sum(fp for _,fp in res),
                             per_entry=res, call_graph_version=cfg.call_graph_version)
```

**Ada call-graph extraction** uses Libadalang name resolution over the whole Solution, including calls that appear in contracts and in ghost code. **Verus extraction** resolves calls and lemma uses from the parsed `verus!` items, including `requires`/`ensures` clauses and `by`/proof blocks.

**Goals outside every subprogram (elaboration and module-level nodes).** GNATprove reports some checks outside any subprogram: checks in package elaboration code, in library-level object initialization, and on library-level declarations. It attributes them to the package. If the graph had subprogram nodes only, any such goal would make the whole Entry_Point metric "not available" under Requirement 11 criterion 24, which would happen for most SPARK Solutions. The graph therefore has, for each package P of the Solution_Version, two implicit nodes named as GNAT names P's elaboration procedures, `P'Elab_Spec` and `P'Elab_Body` ([GNAT RM, implementation-defined attributes Elab_Spec and Elab_Body](https://docs.adacore.com/gnat_rm-docs/html/gnat_rm/gnat_rm/implementation_defined_attributes.html)), with P the Libadalang fully qualified name. The `'` in the name means it cannot collide with a subprogram's qualified name. A goal that GNATprove attributes to P maps to `P'Elab_Spec` when it lies in P's spec file and to `P'Elab_Body` when it lies in P's body file, so the goal is attributable. A library-level package is elaborated only by the binder-generated main program, which is outside the Solution_Version, so no Entry_Point reaches its elaboration nodes. Its goals therefore do not affect Entry_Point results, but they still count in the Proof_Goal counts and in the Task_Outcome, which uses every reported goal. The same rule gives Verus an implicit module-level node per module, used only if experiment E finds an obligation that Verus reports outside every function. Implicit nodes exist only in the call graph: they are not subprograms or functions in the within-Tool counts of Requirement 11 criteria 20–21. Requirement 11 criterion 22 names only subprogram and function nodes, so this reading is listed under Requirements Issues (item 6). The call-graph extraction version is read from configuration and recorded in the Run_Record (Requirement 11 criterion 23); when the graph cannot be extracted or a goal is unattributable, the metric is not available with each reason (Requirement 11 criterion 24). The fraction fully_proved/declared is the only cross-Tool verification measure (Requirement 11 criterion 25; Track reports 38.3). Proving more goals never turns a fully proved Entry_Point into not-fully-proved (Property 34). Per-subprogram and per-function counts stay as within-Tool metrics (Requirement 11 criteria 20–21, 28; Requirement 38 criterion 17).

### Per-goal Goal_Category (Req 12; Decision 114)

Each Proof_Goal's Goal_Category is taken from the Tool's own per-goal check kind or rule through the configured check-kind→category map, **not** from the `gnatprove.out` summary table. SPARK per-goal check kinds and prover come from the `.spark`/SARIF entries (Tool Adapters A); the `gnatprove.out` summary table is used only to cross-check category totals.

```
for g in tool_reported_goals(raw):
    g.goal_category = check_kind_category_map(tool, v).get(g.check_kind, NOT_AVAILABLE)   # Req 12.1,3,8
    if g.check_kind is not None and g.check_kind not in check_kind_category_map(tool, v):
        run.outcome_incomplete = True; report_unrecognized(g.check_kind)                  # Req 12.10
record counts per (category, outcome), zero-filled                                        # Req 12.3
assert for each outcome: sum_over_categories(count) == outcome_count                      # Req 12.9
cross_check(summary_table_totals, category_counts)   # gnatprove.out is a check of totals only (Req 12.4)
```

Flow checks — initialization, Data Dependencies, Flow Dependencies, non-aliasing — are proved by GNATprove's flow analysis and have **no Solver**; the summary table reports them in the Flow column, and their per-goal category comes from their flow check kind (Requirement 12 criteria 4–6; Tool Adapters F). Data and flow dependencies are two categories if the pinned GNATprove reports them as two summary rows and one otherwise (confirmations block; current docs show two). Verus has no native categories; per-function verified/error counts populate the within-Tool metric and Goal_Category defaults to not available unless a label is configured (Requirement 12 criterion 7).

### Goal-status mapping and Task_Outcome (Req 11.1–4, 11.13–19) — total functions

```
for g in tool_reported_goals(raw):
    if g.tool_status in goal_status_map(tool, v): g.goal_outcome = goal_status_map[...][g.tool_status]  # 11.1
    else: g.unmapped = True; run.outcome_incomplete = True                                              # 11.3–4
record total, per-outcome counts, and unmapped count                                                    # 11.13
assert total == sum(outcome_counts) + unmapped                                                          # 11.14

def task_outcome(run):
    if run.outcome_incomplete: return UNSET                              # 11.15
    if run.goal_results_state in {NO_RESULTS, PARTIAL}: return NOT_VERIFIED   # 11.19
    if all(g.goal_outcome == PROVED for g in run.goals):
        if len(run.goals) == 0: run.flag_zero_goal = True                # 11.17
        return FULLY_VERIFIED                                            # 11.16
    return PARTIALLY_VERIFIED                                            # 11.18
```

`task_outcome` is total over `(outcome_incomplete, goal_results_state, completed?, all-proved?)` (Property 8). Re-derivation can clear outcome-incomplete when a later goal-status mapping covers the reported statuses; the re-derived values, including re-derived Entry_Point results, are a new derived record and the Gate re-evaluates using the newest derived record (Requirement 11 criterion 26, Requirement 40 criterion 9).

### Proof_Goal identity within a version, and matching across a Change_Request (Req 11.7–12, 31.2–3; Decision 229)

Within one Solution_Version, identity is `(tool, file, enclosing_unit, check_kind, position_ordinal)` with `position_ordinal` the 1-based rank among goals of the same check kind in the same unit in source order (Requirement 11 criterion 5); the line number is excluded (Requirement 11 criterion 7) and added only by the Reproducer (criterion 8). A position that depends on a missing component is `not available` (criterion 6).

Across a Change_Request the identity-only match is wrong: inserting a check shifts ordinals. The Metric_Collector maps through the patch line mapping (Decision 229):

```
def match_across_cr(pre_goals, post_goals, patch):              # Req 11.9–12
    L = patch.line_map()   # file->file' (or deleted); unchanged line->line'; deleted/replaced-> no line'
    matched = {}           # pre -> post, one-to-one
    # (1) goals OUTSIDE changed hunks: match by tool, mapped file, enclosing unit, check kind, mapped line
    for p in pre_goals where p.line not in patch.changed_hunks:                                 # 11.10
        key = (p.tool, L.file(p.file), p.enclosing_unit, p.check_kind, L.line(p.line))
        q = take_unmatched(post_goals, key, in_position_order=True)   # pair in position order (11.5)
        if q: matched[p] = q
    # (2) goals INSIDE changed hunks: match by tool, mapped file, enclosing unit, check kind, hunk-ordinal
    for p in pre_goals where p.line in patch.changed_hunks:                                      # 11.11
        key = (p.tool, L.file(p.file), p.enclosing_unit, p.check_kind,
               hunk_ordinal(p, side="pre"))         # ordinal among same-check-kind goals on deleted/replaced
        q = take_unmatched_added(post_goals, key)   #   lines (pre) vs added lines (post), counted per side
        if q: matched[p] = q
    removed = [p for p in pre_goals if p not in matched]         # incl goals with NA file/line/unit/kind
    added   = [q for q in post_goals if q not in matched.values()]                               # 11.12
    return matched, removed, added
```

The match is one-to-one: each post-change goal matches at most one pre-change goal (Property 30). For the per-Proof_Goal Stability_Rate under Source_Mutations, the Metric_Collector instead maps the mutant's goals back through the inverse rename map or inverse permutation before matching on identity (Requirement 29 criterion 15; Mutation algorithm).

### Broken_Goal classification (Req 31.2–3, 31.11–14; Decision 229)

```
def broken_goals(cr, solution):                                 # Req 31.2–3
    pre_run  = pre_change_run(cr, solution)   # Req 31.14: earliest-start Primary_Condition Verification_Run on the
                                              #   applied-to Solution_Version that is fully verified + Eligible when
                                              #   Pre_Repair ends; else earliest completed-with-results, not outcome-
                                              #   incomplete run on it (31.12 ensures one exists for a
                                              #   Reference_Repaired_Version by running it first)
    prr      = pre_repair_run(cr, solution)   # Req 31.1 Pre_Repair_Verification_Run
    if not usable(prr) or pre_run is None:
        return NOT_AVAILABLE(reason)                                                            # Req 31.11
    matched, removed, added = match_across_cr(pre_run.goals, prr.goals, cr.patch(solution.tool))
    broke   = [q for p,q in matched.items() if p.outcome==PROVED and q.outcome!=PROVED]  # from Pre_Repair
    added_k = added                                                                      # from Pre_Repair
    removed_k = removed                                                                  # from pre-change
    return {broke, added_k, removed_k}        # three kinds, each with count incl zero (Req 31.3; Prop 29)
```

The three kinds partition the matched/unmatched goals: `broke` and `added` come from the Pre_Repair_Verification_Run, `removed` from the pre-change run (Requirement 31 criterion 3; Property 29).

### Line classification with precedence (Req 14; Decision 119–121)

```
def classify_lines(solution_files, tool, rules_version, escape_spans):
    files = [f for f in solution_files if counted(f)]   # source + provided spec; no drivers/build/generated (14.4)
    text  = pinned_formatter(tool).format(files)        # format first (14.5)
    counts = {cat:0 for cat in FIVE_CATEGORIES}
    for line in nonblank_noncomment(text):              # 14.6
        cats = rules(tool, rules_version).categories_on(line)
        if line within any escape_span: cat = TRUSTED_ESCAPE_HATCH          # 14.9 (incl coverage spans)
        elif cats == ∅: mark line_count_incomplete; report(file,line); return NA   # 14.15
        else: cat = first_in_precedence(cats,
                 [TRUSTED_ESCAPE_HATCH, PROOF_ANNOTATION, SPECIFICATION, FLOW_CONTRACT, EXECUTABLE])  # 14.8
        counts[cat] += 1
    assert sum(counts.values()) == len(nonblank_noncomment(text))           # invariant 14.13
    return counts
```

In_Source_Limits classify as proof annotation (14.10). Added-line counts come from the formatted diff Starting_Code→Solution_Version (14.12). Line counts are recorded even when the run failed or did not compile (14.1, Decision 122). The pinned formatter is used **only** for line counting now — not for the specification hash (Decision 226).

### Escape-hatch and In_Source_Limit scanning (Req 15.1–6, 15.12–16)

Scan the parsed source (not raw text) so matches inside comments and string literals are excluded by construction (15.1). For each source-text Escape_Hatch kind in the versioned list, record occurrences with location and enclosing unit; for span kinds (`SPARK_Mode => Off` / `pragma SPARK_Mode(Off)` as one kind, `#[verifier::external_body]` / `#[verifier::external]`) record first/last line of the excluded/trusted region (15.4–6). Record counts per kind, zero where none (15.2). The unanalyzed-unit and code-outside-`verus!` kinds come from the coverage check above (15.8–9). If a list cannot be read or a file cannot be scanned, mark escape-hatch-incomplete and list what failed (15.16). In_Source_Limits are scanned the same way with their value and an exceeds-cap flag (15.15).

### Scheduling and capacity (Decisions 64, 82, 184; Requirement 8 criterion 9)

The Scheduler turns every pending unit of work into a job in the Results_Store service's live queue and dispatches jobs so that timed measurements never contend.

```
JOB KINDS and PRIORITY (highest first):
  1. scored runs of an active Work_Period, Task or Repair:
       - each commit's Primary_Condition Verification_Run and its per-commit Test_Vector execution  # Req 10.1
       - the Pre_Repair_Verification_Run of an applied Change_Request                          # Req 31.1
         (preceded, via depends_on, by the Verification_Run on the applied-to version where     # Req 31.12
         Req 31.12 requires one)
  2. paired Z3_Only re-run of a scored SPARK Task commit                              # Req 7.3
  3. query-archiving Verification_Run (Req 35.4), Mutated_Run (Query/Source), then
     Solver_Version_Change re-runs                                                    # Req 27
  4. Performance_Batch (scored-VM-EXCLUSIVE)                                          # Req 32
  5. Change_Request fan-out: "apply the next Change_Request" (Req 30.4, 30.7–8). UNTIMED; needs no
     scored-VM reservation until it enqueues the Pre_Repair_Verification_Run at priority 1.
  6. reproductions (off the Hardware_Class allowed; Decision 197)

REPAIR ORDERING (Req 31.1):
  - the Participant_Environment opens a Repair only after the JobEvent "finished" of its
    Pre_Repair_Verification_Run, so no Repair invocation or commit can precede that run.

QUEUE STATE AND AUDIT:
  - each job's live queue row (pending -> reserved -> running -> done | abandoned) is mutable operational
    state in the Results_Store service, outside the evidence hash chain;
  - each transition appends one immutable JobEvent that references the job: enqueued; reserved on host H;
    started; finished (with the Run_Record, Refusal_Log entry, or Change_Request application it produced);
    abandoned (with the reason);
  - on service restart, each job's queue state is checked against its newest JobEvent.

CAPACITY:
  - exactly one TIMED measurement job runs in the scored VM at a time (Decision 236);
  - a Performance_Batch holds the scored VM exclusively for the whole batch so interleaving is undisturbed;
  - Participant invocations use the same native ARM64 guest and platform locks but are not timed measurements;
  - dispatch requires the approved manifest match, AC power, power mode, thermal/load checks, guest exclusivity,
    cgroup v2, and the declared fixed cpuset.

RETRY:
  - scored runs (priority 1, incl Pre_Repair and Repair commit runs), Z3_Only re-runs, Mutated_Runs,
    Performance_Runs: NO automatic retry (a retried measurement would be a different run); a Runner crash
    before the append is handled by Req 8.9 reconstruction, not by re-queueing;
  - Change_Request application and reproduction jobs may be re-queued only if they produced no record
    (no Change_Request application, no Run_Record); the abandoned job keeps its JobEvent history.

BACKPRESSURE: queue depth and the number of reservable hosts come from the capacity model (Architecture);
  the pilot replaces its provisional terms.
```

The wait for the Pre_Repair_Verification_Run falls inside the elapsed repair time, which Requirement 31 criterion 5 measures from the application timestamp. Top priority keeps that wait short, and the run's end timestamp lets a report state it.

### Protocol_Gate evaluation and re-evaluation (Req 20–26, 28)

```
def evaluate(run):
    if run.run_kind == reproduction:
        return NotGated(run, "Reproduction_Runs are not gated")   # 26.9: result returned to the caller;
                                                                   #   no Gate_Decision, no exclusion reason,
                                                                   #   no Refusal_Log entry
    reasons = []
    reasons += incompleteness_consequences(run)        # Dec 138: env/escape/outcome->invalid;
                                                       #   artifact->invalid iff needed; timing/line->metric NA
    if run.execution_profile == DEVELOPMENT_CONFIRMATION:
        reasons += development_provenance_check(run)   # missing/contradictory fields -> invalid (Req 23.13–15)
        reasons += [unscored("development-noncomparable")]
        if prohibited_development_activity(run):
            reasons += [invalid("development-profile-prohibited-activity")]
    else:
        reasons += scored_hardware_exact_match(run)    # manifest hash + controller/guest/allocation/cgroup/
                                                       # cpuset/power/thermal/load/platform/image fields;
                                                       # native linux/arm64 and no emulation (Req 23.7,11,16–17)
    if run.run_kind in {verification, mutated}:
        if not test_vector_execution_gated(run):
            defer(); return None                       # Req 22.2 defer until TV execution has a Gate_Decision
        reasons += spec_freeze_check(run)              # Req 21 / Req 28.7–9,12–13 for a mutated spec
        reasons += test_vector_check(run)              # Req 22
        reasons += escape_hatch_check(run)             # Req 24 (incl unpermitted unanalyzed-unit occurrences)
    if run.run_kind in {verification, mutated}:
        reasons += environment_and_settings_check(run)        # profile-aware image lock; ordinary runs require
                                                              # exact scored hardware-manifest and native ARM64 match.
    if run.run_kind in {test_vector, performance}:
        reasons += environment_and_settings_check_flags(run)  # profile-aware image lock + compiler flags;
                                                              # development Performance_Runs are prohibited above
    reasons += signoff_and_superseded_spec(run)        # Req 20.21,23 ; Req 30.10
    eligible = (reasons == [])                          # 26.2
    latest = latest_gate_decision(run)
    if latest and same(latest, eligible, reasons): return None            # 26.10 / Dec 136
    return append(GateDecision(run, eligible, reasons, inputs=snapshot()))  # 26.1,6
```

Three deferral/scoping fixes over the earlier draft: for a Reproduction_Run the Gate returns a **not gated** result to the caller and stores nothing: no Gate_Decision, no exclusion reason, and no Refusal_Log entry (Requirement 26 criterion 9, Decision 197). The "refuse the evaluation" of criterion 9 means the Gate declines to evaluate; the Refusal_Log holds only runs and invocations that the Runner refuses to start (Requirement 8 criterion 14, Requirement 9 criterion 7); a Verification_Run's **first** evaluation is deferred until the per-commit Test_Vector execution has its own Gate_Decision (Requirement 22 criterion 2), and if that Test_Vector result never arrives the gate applies a configuration timeout after which it evaluates the Verification_Run with the missing Test_Vectors treated as "no recorded result" (unscored, Requirement 22 criteria 6–7) and re-evaluates if the result later arrives (Requirement 26 criterion 15); and Test_Vector executions and Performance_Runs get the compiler-flag/environment checks (Requirement 23 criterion 6, Decision 185), not the Prover_Settings/Solver-set checks (Decision 134). Determinism (26.4): `evaluate` is a pure function of the Run_Record plus the snapshot of inputs (Property 12). Re-evaluation triggers (26.15, Decision 140) enqueue the affected scope exactly as the requirement lists; idempotence means no new Gate_Decision when nothing changed (Property 13).

### Reference_Solution_Version selection (Req 26.19–20; Decision 150)

When a Work_Period (not a Repair) has ended and every Primary_Condition Verification_Run on its commits has a Gate_Decision, select the **last** commit whose Primary_Condition Verification_Run is fully verified with an Eligible Run_Record; if none, record "no Reference_Solution_Version" (26.20). Recording it asks the Scheduler to fan out stability, performance, and maintenance runs. The result equals the last Eligible fully-verified commit of the Work_Period by construction (Property 33).

### Effort_Proxy derivation and active time (Req 17; Decisions 97–107) — from records only

```
start = task_start_event(p,t,tool).timestamp                              # 17.5
ffvc  = earliest commit whose Primary Verification_Run is fully_verified AND Eligible   # 17.3
invs  = [i for i in invocations(p,t,tool) if i.ts <= ffvc.commit_time]     # 17.6
iterations = count i where i.checked_source_hash != prev.checked_source_hash (first counts)  # 17.7–8
calendar_time = ffvc.commit_time - start                                   # 17.9
# active time: standard break model — remove each gap between consecutive invocations/commits
# longer than the configured idle-gap threshold (Decision 101). Invocations and commits are the ONLY
# activity signals the Harness has (Req 17.1), so a long think-with-no-invocation reads as a break;
# this is a stated limitation, not a defect.
active_time   = calendar_time - sum(gap for gap in gaps(invs+commits) if gap > idle_gap_threshold)  # 17.10
post_verif    = [i for i in invocations if i.ts > ffvc.commit_time]        # 17.12
if no ffvc: iterations = elapsed = NOT_REACHED; record all invs + elapsed-to-last (17.14–15)
```

Derived only from Task_Start_Events, Invocation_Records, commits, and the Verification_Runs on those commits (17.1, 40.2), so it re-derives from the Results_Store with no Tool invocation (Properties 22, 23). Active time never exceeds calendar time because every removed gap is non-negative (Property 24). Track 3 measures the Functional_Correctness Solution from the AoRTE Solution's first fully verified commit (17.11).

### Source and Query Mutations, scope-aware, and Stability_Rate (Req 27–29; Decisions 141–161)

Deterministic from recorded parameters so the archived mutant is reproducible byte-for-byte (27.14, Property 19):

```
Source_Mutation(kind, seed):  rng = seeded(seed)
  identifier_renaming:    # scope-aware, via the resolver (Libadalang / verus_syn helper; DD10)
     resolve every declaration and ALL references bound to it;
     RENAMABLE = the declarations of the Solution_Version EXCEPT
       - names that the immutable Test_Drivers or Build_Files reference,
       - compilation-unit / package names bound to file names (GNAT naming rule),
       - names whose binding crosses the Solution_Version boundary: library names (vstd, Ada/SPARK
         libraries), an impl of a library trait's method, an Ada overriding of a library type's primitive;
     if RENAMABLE is empty -> MutationNotRun("no renamable declaration")          # Req 27.18; NOT a discard
     draw the declarations to rename from RENAMABLE only, and each new name from a fresh-name generator that
       avoids every name visible in each affected scope (incl Ada case-insensitive collisions, overload sets,
       and hiding), so the map is bijective and binding-preserving by construction;
     apply the map to each renamed declaration and to every reference to it (Req 28.2);
     record the rename map in the Run_Record (Req 27.11).
  declaration_reordering:
     LEGAL = the orders that respect the language rules:
       Ada: the TOPOLOGICAL orders of the declaration dependency graph within each declarative region
            (declare-before-use and freezing rules; each declaration stays in its region and part);
       Rust/Verus: any order of the items within a module, except `macro_rules!` definitions, which are
            textually scoped and keep their position relative to their uses;
     a second legal order exists exactly when some region holds two declarations neither of which depends,
       directly or transitively, on the other; if none does -> MutationNotRun("no second legal order")  # Req 27.18
     draw a random legal order other than the original (randomized topological sort per region, redrawn while
       it equals the original); record the permutation (Req 27.11). Independent draws can repeat a
       permutation when few legal orders exist; each run still reproduces from its seed.
  -> store mutated sources; compile + run base Test_Vectors BEFORE the Tool (28.1);
     DISCARD only when the mutant fails to compile or fails a Test_Vector: record the reason (compile failure,
       or the failing Test_Vector ids), end the run without the Tool (28.3–4), and count the discard per Task,
       Tool, and Source_Mutation kind (Req 28.11);
     a MutationNotRun result is a MutationNotRunRecord in the Results_Store, not a Mutated_Run, and is never
       counted as a discard.
Query_Mutation(kind, params): applies to ALL saved queries of the base run in one Mutated_Run (27.5, Dec 157)
  symbol_renaming / assertion_shuffling / solver_seed_change            # Mariposa kinds
  per Decision 232: for a Solver whose query format is not SMT-LIB (confirmations block; e.g. Alt-Ergo under
     GNATprove), symbol_renaming and assertion_shuffling are NOT applicable; solver_seed_change applies only
     where the Solver accepts a seed; the excluded Solvers are recorded per Proof_Goal (Req 27.13);
  SPARK: for each Proof_Goal, send the mutated form of its saved query to each Solver of the applied Solver set
     of the base Run_Record for which the Mutation kind is applicable (27.6); a Solver of that set with no
     saved query for the goal is recorded as a Solver without a saved query (27.20)
  -> semantics-preserving by construction (28.6)
Solver_Version_Change(v): re-run Reference_Solution_Version with alternate Solver image (27.9, Req 5.2)
```

Counts are config, identical across Tools/Tasks (27.10, Decision 151). A Solver-seed batch also runs one default-seed re-run over the same applicable Solvers (27.17, 27.19). Passing: Source/Solver-version run fully verified (29.4); Query_Mutation run where, for each goal with saved queries that the Tool would try on at least one applicable Solver, at least one applicable Solver proves the mutated query within base limits (29.5, 29.16). Stability_Rate = passing / counted, excluding discarded, invalid, default-seed, reproduction, and all-not-decided runs (29.8); not available if none counted (29.9). Among counted runs, counted = passing + failing (Property 28). Source_Mutation goals map back to the base run through the inverse rename map / permutation before identity matching (29.15; the mutant specification is freeze-checked by applying the recorded mutation to the frozen Translation and comparing Element_Hashes, 28.7–9, 12).

**Property 19 replacement (Req 28.2, 27.14).** For every identifier-renaming Source_Mutation: (a) applying the inverse rename map to the mutant yields the original Solution bytes under formatting-independent token comparison, and (b) the resolved binding graph of the mutant equals the resolved binding graph of the original under the rename map (no reference left bound to a renamed-away declaration, no new capture).

### Performance_Batch: samples, interleaving, pinning, timing (Req 32–33; Decisions 176, 184–190, 231)

```
one TIMED REPETITION = one process launch of the Test_Driver of the configuration that:
   1. loads the Performance_Input (not timed),
   2. runs `inproc_warmup` in-process warm-up iterations of the kernel. They are NOT timed and are part of the
      driver harness (count declared in the Harness_Configuration); they are not the warm-up repetitions of
      Req 32.7;
   3. times ONE repetition: the kernel run the declared inner-loop count (Req 32.8). It reads
      clock_gettime(CLOCK_MONOTONIC) for wall-clock and clock_gettime(CLOCK_PROCESS_CPUTIME_ID) for CPU time
      (all threads of the process, which Track 7 needs) immediately before and after, so process start-up and
      input loading are excluded (Req 33.1, Dec 188);
   4. writes wall_us, cpu_us, and the output checksum, then exits.
one UNTIMED WARM-UP REPETITION (Req 32.7) = the same launch, with its times not recorded as a timed repetition.
batch = Performance_Runs for the Reference_Solution_Version + the Task's Unverified_Baselines (Req 32.4–5):
   one Performance_Run per (Performance_Configuration, Performance_Input).
schedule (Req 32.6–7, Dec 184):
   phase 1, at the start of the batch: the `warmup` untimed launches of each Performance_Run (Req 32.7);
   phase 2: the N timed launches of ALL Performance_Runs of the batch, interleaved in the declared scheme order
     (Req 32.6). Default scheme: randomized blocks. There are N blocks; each block holds one timed launch of
     every Performance_Run, in an order drawn from the recorded scheme seed. Each Performance_Run therefore
     gets exactly N timed launches, spread across the whole batch.
   launches per batch = configurations × inputs × (warmup + N)
   launches run inside a container per image, started once per batch, so container start-up is outside every
     launch.
pinning (Req 32.13–14, Dec 231, 236):
   non-Track-7 run -> pin every process/thread to the one fixed guest core in the approved manifest;
   Track 7 run      -> pin to the approved fixed multi-core guest cpuset (size = the Verification_Run core count,
                       Req 6.7), the same set for every run of the batch.
   mechanism: cgroup v2 cpusets inside the native Linux ARM64 Podman VM. Scored mode uses rootful Podman inside
   the VM by default. Delegated rootless cgroups are permitted only when a confirmation records equivalent
   controller delegation, accounting, and cpuset enforcement. Before each batch the provider verifies the
   effective cpuset, guest cgroup identity, VM exclusivity, controller AC power and power mode, and passing
   thermal/load policy. Any mismatch refuses the batch; loss of a condition during a batch stops it. A
   repetition whose pinning cannot be applied is failed with cause "pinning failed" (Req 32.19). Every warm-up
   and timed launch starts inside the cgroup, so pinning covers every repetition.
per repetition (= per launch): per-repetition time limit (Req 32.15) and output-checksum check (Req 32.16–17).
   The Runner kills a launch that exceeds the per-repetition limit plus a declared allowance for start-up,
   input loading, and in-process warm-up; a launch whose own timed repetition exceeds the limit is also
   recorded failed with "time limit exceeded".
```

Statistics: median and spread (IQR, min, max) over normally-completed repetitions, as decimal strings (33.2–3); ratio to the same-batch baseline median per baseline language (33.4, Decision 190); if fewer than N complete, mark median/spread/ratios incomplete and exclude from Headline_Results (33.5–6). ([CLOCK_MONOTONIC and per-process CPU clocks are POSIX `clock_gettime` clock ids.])

### CPU time accounting (Req 13.1–8, 13.12)

```
total CPU of a run (Req 13.3,13): inside the guest, read cgroup v2 `cpu.stat` field `usage_usec` for the
    run's cgroup immediately BEFORE and AFTER the Tool invocation; record the guest cgroup identity and effective
    fixed cpuset with the samples. total_cpu = (after - before) usec -> ms. This sums user+system CPU over every
    process the invocation starts directly or indirectly, including all Solver processes. Controller-native
    process CPU is never included because no benchmark process may execute on macOS.
per-Solver CPU (Req 13.5 SPARK, 13.6 Verus):
    - a wrapper around GNATprove's bundled provers is impossible (GNATprove spawns them itself), so per-Solver
      CPU is attributed by executable identity using Linux process accounting over the run's container:
      a cgroup-scoped eBPF accumulator on the sched_process_exit tracepoint sums each exited task's CPU by
      executable path (z3/cvc5/altergo/colibri), reading the task's accumulated run time; taskstats/psacct is
      the fallback where eBPF is unavailable.
    - Verus: Z3 runs as a separate child process (Command::new("z3") -smt2 -in), so its process-tree CPU is
      directly attributable; cross-check against Verus's reported SMT time (Tool Adapters G).
    FALLBACK: where per-Solver CPU cannot be attributed, record Solver CPU time "not available" and mark ONLY
      that field timing-incomplete (Req 13.11), leaving total CPU intact.
wall-clock (Req 13.1): Tool-invocation start to exit (Query_Mutation run: first to last Solver process); container
    start-up recorded separately (Req 13.2); cores recorded (Req 13.8); RUSAGE_CHILDREN is used only to cross-check
    a direct parent/child case (Verus->Z3), never as the authoritative total.
invariant: solver_cpu_ms <= total_cpu_ms whenever both are available (Req 13.12, Property 3).
```

With GNATprove parallelism above one core and several provers, provers may race on one goal and the first success interrupts the others; under step limits the Goal_Outcome stays deterministic, but the proving Solver and the per-Solver CPU split do not (Introduction). The Metric_Collector records, per goal, which Solver proved it (from the `.spark`/SARIF prover field) and notes that per-Solver times carry this non-determinism (Tool Adapters C, A).

### Development-confirmation report selection (Req 37.30–32)

Track_Report selection begins with `execution_profile == ordinary`, `timing_comparability == benchmark-comparable`, and a Gate_Decision that records an exact approved hardware-manifest and native `linux/arm64` scored-lock match. This filter applies before eligibility, exclusion counts, plots, descriptive summaries, effect sizes, confidence intervals, paired tests, and mixed-effects models. Pilot filtering is a separate later predicate over `Study_Phase`. Development evidence is never mislabeled as pilot data; `development_confirmation_report()` selects only the development profile and presents no benchmark comparison.

### Statistics: unit of analysis (Req 37.18–22; Decision 191)

Because each novice does each Task in one Tool only (Decision 3), the pairing is per Task, not per Participant. The Report_Generator, following the pre-registered analysis plan:

```
primary (where the sample allows): a mixed-effects model with crossed random effects for Participant and Task
    and Tool as a fixed effect; a GLMM (logistic) for binary outcomes such as fully-verified.         # Req 37.22
    fitted in the pinned R image (DD1), called as `Rscript fit.R in.json out.json`:
        continuous: lme4::lmer(y ~ tool + (1 | participant) + (1 | task))
        binary:     lme4::glmer(y ~ tool + (1 | participant) + (1 | task), family = binomial(link = "logit"))
    in.json: formula, family, and data rows; out.json: estimates, standard errors, confidence intervals,
    convergence diagnostics, and the R and lme4 versions, which the Track_Report records.
secondary (paired, per Task):
    continuous metric -> aggregate each Tool's values ACROSS Participants to one per-Task value (median),
        pair the two Tools by Task, run Wilcoxon signed-rank over the paired per-Task values.          # Req 37.18
    binary "fully verified" -> one binary per Task per Tool as the analysis plan declares (e.g. "verified by the
        majority of Participants" or "verified by at least one Participant"), pair by Task, run McNemar.# Req 37.19
effect size: Cliff's delta or Hodges–Lehmann per the plan, bootstrap CI at declared level/resamples.   # Req 37.20
multiplicity: Holm over all tests in the Track_Report; report unadjusted and adjusted p-values.        # Req 37.21
    Wilcoxon, McNemar, bootstrap, and Holm run in SciPy/statsmodels inside the Harness (DD1).
```

All of these choices — the per-Task aggregation, the McNemar binary, and whether the sample allows the mixed-effects/GLMM primary — are fields of the pre-registered analysis plan in the Harness_Configuration, so the report is deterministic and the analysis is fixed before data (Property 25).

### Reproduction matching and the pilot acceptance rule (Req 39; Decisions 196, 230)

Inputs come only from the Run_Record and referenced commits/artifacts (39.2,5); Prover_Settings are read from the recorded Corpus commit. Functional match rules are unchanged. Timing is comparable only when the Reproduction_Run exactly matches the recorded approved Scored_Hardware_Identity_Manifest and native `linux/arm64` scored image lock; otherwise the Reproducer reports the values but labels every timing comparison off-class and noncomparable. The comparison record stores both manifest identities and all mismatch details. Reproduction_Runs are never gated.

Pilot acceptance (Testing Strategy) does **not** require every reproduction to match. The deterministic components must match exactly — metric re-derivation, mutant regeneration, report/export regeneration, and the hash/artifact integrity checks. Verification_Run reproduction, which depends on Solver timing and scheduling, must meet a **declared match-rate threshold** across the pilot's Eligible fully-verified runs, and **every mismatch is investigated** and recorded; a mismatch rate above the threshold blocks acceptance. Pilot records are kept out of Headline_Results by the Study_Phase rule (Decision 230).

### Development-profile dispatch and fail-closed classification (Req 5.18–24, 8.19–20, 16.11–15, 23.12–15; Decisions 235 and 236)

```
def prepare_development(request, controller, provider, lock_set):
    require request.activity in DEVELOPMENT_ALLOWLIST
    reject request.activity in {participant, scored, mutation, performance, maintenance, benchmark_reproduction}
    inspection = provider.inspect()
    guest = guest_probe_inside_linux_worker(provider)  # never macOS /proc or /sys
    lock = lock_set.exact(profile="development_confirmation", tool=request.tool,
                          role=request.image_role, platform=request.platform)
    observed = inspect_raw_descriptor_and_versions(provider, lock)
    missing, contradictions = compare(inspection, guest, observed, lock)
    if missing or contradictions:
        refuse_or_mark_invalid(missing, contradictions)
    result = provider.execute_in_image(lock.platform_manifest_digest,
                                       platform=lock.platform, network="none", argv=request.argv)
    return record(result,
                  execution_profile="development_confirmation",
                  timing_comparability="development-noncomparable",
                  provenance={controller, inspection, guest, lock, observed})
```

Classification is fail-closed. Unknown provider version, guest architecture, cgroup version, emulation mode, platform descriptor, input closure, or observed version is an explicit missing fact. Every development-profile result, whether native `linux/arm64` or emulated `linux/amd64`, is `development-noncomparable` and unscored. The confirmation writer refuses development-profile evidence. Tasks 24–26 use the separate scored path: independently built native `linux/arm64` locks plus an exact match to the approved Scored_Hardware_Identity_Manifest.

### Platform-aware image construction and proprietary inputs

The image builder accepts `(profile, platform, image_role, tool)` and always passes an explicit `--platform`. Development and scored native `linux/arm64` builds write separate lock entries, and emulated `linux/amd64` may write only a development lock. After building or pulling, the builder reads the raw OCI descriptor through registry APIs, `skopeo inspect --raw`, or an equivalent source. For an index it hashes the raw index and selects exactly one `linux/arm64` descriptor; for a single manifest it hashes that manifest. Podman's local image/config ID is recorded separately and cannot fill a missing descriptor field. Base-image identity uses the same selected-platform rule. `input_closure_hash` is the canonical hash of every verified build input identity, Containerfile, vendored dependency tree, byte-affecting build argument, and helper source revision. Promotion to scored status requires an independent build, complete runtime closure, approved scored hardware manifest, and review; copying a development lock is not promotion.

Proprietary SPARK distributions and Libadalang inputs enter through secret mounts or equivalent ephemeral file descriptors, never command arguments, environment values written to manifests, build layers, logs, or checked files. Each input has a predeclared SHA-256 verified before a build starts. Archive validation rejects absolute member paths, `..` traversal, symbolic and hard links, devices, FIFOs, sockets, unexpected members, duplicate normalized paths, and any runtime-closure file absent from or different from the declared closure. Extraction occurs into an empty staging directory with no credential copied into the build context. The built image is probed for the complete expected runtime closure and for unexpected Tool/Solver/parser executables or libraries before its lock can be written. Missing proprietary SPARK/Libadalang, Verus, alternate-Solver, baseline, or R/lme4 inputs produce structured external-prerequisite results for the affected image closure; architecture promotion never fabricates an input, image lock, successful Tool run, or confirmation.

### Offline runs and network isolation (Req 5.16–17, 1.14; Decision 233)

```
before the FIRST process of ANY run (incl Reproduction_Runs):
   start the container with --network=none and verify isolation (no default route / no reachable address);
   if isolation cannot be established -> refuse the run, start no process, report "network could not be disabled"
                                                                                   # Req 5.17
dependencies:
   Verus/Rust: `cargo vendor` output under corpus/.../vendor/<tool>/ + a .cargo/config.toml source replacement,
               built with --offline (and --frozen in CI) so Cargo reads only vendored crates;              # Req 1.14
   Ada/SPARK:  dependencies are in the pinned image or vendored under corpus/.../vendor/spark/ and referenced
               only by the Build_Files;                                                                    # Req 1.14
   Build_Files reference only the pinned image or vendored copies (Req 1.14), so no run fetches anything.    # Dec 233
```

Disabling the network makes a dependency fetched at run time impossible, which is what keeps the pinned environment stable across runs and reproductions.

### Counterbalancing and novice assignment (Req 25.3, 25.7, 25.11, 25.13; Decisions 3, 4, 14)

```
corpus declares, per Track, a split of the Track's Task list into TWO matched Task sets (matching rule — e.g.
    same topic coverage, comparable size — declared in the Corpus);                                    # Req 25.3,7
novice scheme (Req 25.3), two factors, with k Tasks in each matched set:
  factor 1, complete: Tool order (SPARK first | Verus first) x Task-set assignment (set A in SPARK and B in
      Verus | A in Verus and B in SPARK) = 2 x 2 = 4 cells; 16 novices (Decision 1) fill each cell 4 times;
  factor 2, within-set Task order: a balanced Latin square over the k Tasks of a set, which needs m = k orders
      when k is even and m = 2k (the square and its mirror image) when k is odd. The scheme lists this full set
      of m orders; order i applies to both sets (each set has its own square of the same size).
  entries: the 4·m pairs (cell, order index), listed in a fixed sequence in which every 4 consecutive entries
      cover the 4 cells and each cell meets the orders in turn. Default: entry j = (cell j mod 4,
      order (⌊j/4⌋ + j mod 4) mod m). Each entry names the Tool order, the matched Task-set pair and its
      assignment to the Tools, and the Task_Order (each Tool's set in order i, in Tool order).
enrollment: assign the next scheme entry in ROUND-ROBIN order over that sequence (Decision 14); record scheme
    version, entry, cell, and order index;                                                                # Req 25.3
    set each Tool's Task set and Task_Order from the entry; the two Tools get disjoint sets so each novice does
    each Task in one Tool only (Decision 3); reject an enrollment whose sets share a Task or are not the entry's
    matched pair (Req 25.7).
balance: factor 1 is exact whenever the number of novices is a multiple of 4. With 16 novices the square is
    usually incomplete: it is full only when 16 novices cover all 4·m entries an equal number of times. The
    full balance that the square gives (each Task equally often in each position and right after each other
    Task) needs every order used equally often, so it is exact only when the number of novices per Task set
    is a multiple of m. Example: k = 4 gives m = 4 and 16 entries, each used once by the 16 novices (exact);
    k = 5 gives m = 10, and 16 novices use 16 of the 40 entries (inexact).
expert: Task_Order = a recorded random permutation of the assignment (Req 25.11).
at enrollment close (Req 25.13): for each scheme entry report the count of novices assigned and the max-min
    spread; round-robin assignment keeps this spread <= 1 and keeps the per-cell counts within 1 (Property 32).
    The report also states which orders were used and the resulting position imbalance: for each Task set,
    Tool, Task, and position, the number of novices who had that Task at that position.
```

### Export round trips (Req 36.10, 36.12–13)

Canonical-JSON records (JCS, DD9) serialize losslessly: parsing the JSON export yields every field with equal value and type, and absent fields stay absent (36.12, Property 16). CSV is one file per record type with list-valued fields in long-format child files keyed by parent id, large content referenced by artifact hash (36.8, Decision 210); a sentinel distinguishes absent from empty string (36.13, Property 17). Determinism: same view+filters+records+Harness version ⇒ identical bytes apart from the generation timestamp (36.10, Property 18). Because times are integer ms and statistics are decimal strings, no binary float ever appears in a hashed or exported record, so round trips are exact.

## Tool Adapters

Each item in the Introduction's "Tool behavior to confirm in design" list is resolved below as: **Documentation** (what current docs/source confirm, cited), **Uncertain** (what remains open for the *pinned* versions), and **Experiment** (what the implementation must run to confirm). Every unconfirmed detail lives in the Harness_Configuration confirmations block, so the pinned-version answer is data, not code. The confirmation experiments run as part of the pilot against the pinned Container_Images on small fixture Tasks (Testing Strategy); their outputs populate the confirmations block that the WHERE-clause requirements read. Content from external sources is paraphrased for compliance with licensing restrictions.

### GNATprove invocation (Req 1.11, 6.1–8, 7, 13, Decision 83)

- **Documentation.** `--level` is a shorthand that expands to a collection of `--prover`, `--timeout`, `--memlimit`, `--steps`, `--counterexamples` values, and — critically — only `--prover`, `--timeout`, `--proof`, and `--counterexamples` take precedence when both `--level` and an underlying switch are set; `--steps` and `--memlimit` are **not** listed among the overriding switches, so mixing `--level` with explicit `--steps`/`--memlimit` is ambiguous ([How to Run GNATprove, SPARK UG](https://docs.adacore.com/spark2014-docs/html/ug/en/source/how_to_run_gnatprove.html)). `--steps` gives machine-independent, repeatable results; `--level` explicitly does not. `-f` forces reanalysis (disables per-unit caching); `--replay` reuses session results; `--memcached-server` caches across runs. `-j N` runs proofs in parallel; `-U` analyzes all units of the project ([Command Line Invocation, SPARK UG](https://docs.adacore.com/spark2014-docs/html/ug/en/appendix/command_line_invocation.html)). `--checks-as-errors=on` makes unproved checks errors; `--counterexamples=off`, `--proof-warnings=off` exist. GNATprove analyzes the units of a project independently and stops when a unit contains an error, so other units may go unanalyzed; `-k` makes it analyze all units even when errors are present ([How to View GNATprove Output, SPARK UG, 7.2.5 Errors and Completeness of Analysis](https://docs.adacore.com/spark2014-docs/html/ug/en/source/how_to_view_gnatprove_output.html)).
- **Design decision.** Do **not** use `--level`. The Prover_Settings set every switch explicitly: `--prover=<declared set>`, `--steps=<declared>`, `--timeout=<backstop>`, `--memlimit=<declared>`, `--proof=per_check:lazy`, `--counterexamples=off`, `--proof-warnings=off`, `-k`, and `-j<declared core count>` (Requirement 6 criterion 7). `-k` keeps one unit's error from silently leaving other units unanalyzed; the subprograms of a unit whose analysis was incomplete are then reported as unanalyzed-unit occurrences by the coverage check (Analysis-coverage algorithm, item M). Caching is disabled (Decision 83): pass `-f`; never pass `--replay` or `--memcached-server`; set no `Proof_Dir` session reuse in the Build_Files; start each run in a clean object directory (Requirement 6 criterion 8). Analyze all project units with `-U` (Requirement 1 criterion 13). Consider `--checks-as-errors=on` so the process exit status reflects unproved checks (confirmed by experiment under item K).
- **Uncertain.** Whether `--checks-as-errors=on` interacts cleanly with the chosen report mode on the pinned version; the exact `--memlimit` behavior (ineffective on macOS, irrelevant on the Linux Hardware_Class).
- **Experiment.** On the pinned GNATprove, run a fixture with the explicit switch set, confirm the effective settings via `--report=provers`/the `--output-header` command line, and record them; confirm `--checks-as-errors=on` changes the exit status on an unproved fixture. Store the result in the confirmations block.

### Verus invocation (Req 6.1–7, 7, Decision 82; Verus threads)

- **Documentation.** Verus verifies functions in parallel; `--num-threads N` sets the thread count and defaults to available parallelism minus one, so the declared core count must be passed explicitly ([verus `config.rs`](https://github.com/verus-lang/verus/blob/main/source/rust_verify/src/config.rs)). `--rlimit FLOAT` sets the SMT resource limit (CLI default 10; 0 is rejected) and Verus scales it to the solver's `rlimit` option by a per-solver constant (`RLIMIT_PER_SECOND_Z3`, `RLIMIT_PER_SECOND_CVC5`) ([verus `verifier.rs`](https://github.com/verus-lang/verus/blob/main/source/rust_verify/src/verifier.rs)). `--multiple-errors N` controls per-function error search (0 = at most one; default 2 makes extra queries after the first failure). `--no-auto-recommends-check` disables the post-failure recommends check; both the recommends check and `--multiple-errors` add queries after a failure and change timing. `--output-json` emits structured results and timing. `--smt-option smt.random_seed=N` sets a whole-tool SMT seed. `-V no-solver-version-check` disables the solver-version check (needed for Solver_Version_Change). ([verus `config.rs`](https://github.com/verus-lang/verus/blob/main/source/rust_verify/src/config.rs))
- **Design decision.** Prover_Settings pass `--num-threads <declared core count>` (Requirement 6 criterion 7), `--rlimit <declared>` explicitly, `--multiple-errors <declared>` and the recommends-check choice (`--no-auto-recommends-check` or not) explicitly — both are declared in Prover_Settings because both change the query set and the timing — and `--output-json`. Solver_Version_Change runs add `-V no-solver-version-check`. The whole-tool seed kind uses `--smt-option smt.random_seed=N`; the Query_Mutation seed kind edits the saved queries directly (query capture/replay below).
- **Uncertain.** The exact scaling constants and JSON field nesting on the pinned version; whether `--num-threads 1` is needed for fully reproducible per-Solver timing.
- **Experiment.** Record the effective settings, the rlimit scaling, and the JSON schema from a fixture under `--output-json`; store in the confirmations block.

### A. GNATprove `gnatprove.out`, `.spark` files, and SARIF (per-goal source of truth)

- **Documentation.** `gnatprove.out` in the `gnatprove` subdirectory of the object directory starts with a per-category summary table; `--output-header` adds a header with version and command line ([How to View GNATprove Output, SPARK UG](https://docs.adacore.com/spark2014-docs/html/ug/en/source/how_to_view_gnatprove_output.html)). The `.spark` files sit in the same subdirectory. GNATprove also writes `gnatprove.sarif` in that subdirectory, in SARIF format, with source locations relative to a `%SRCROOT%` base URI ([same page, Results in SARIF format]).
- **Uncertain.** The internal JSON schema of `.spark` files is not a stable published contract and varies across releases.
- **Experiment.** On the pinned GNATprove, record the `gnatprove.out` columns, the SARIF schema, and the `.spark` per-check fields (check kind, prover/how_proved, file/line, subprogram, steps/time under `--report=statistics`). The per-goal Goal_Category, proving Solver, and enclosing subprogram come from the SARIF entries (preferred) or `.spark` JSON; the summary table is used only to cross-check category totals (per-goal category algorithm). The chosen source and field map go in the confirmations block; an uncovered check kind marks the run outcome-incomplete (Requirement 12 criterion 10). *Elaboration nodes:* on fixtures with checks outside every subprogram (a library-level object initializer that needs a range check, a check on a library-level declaration such as a constrained constant, a check in a package body's statement part, and a package nested in a subprogram), record which entity GNATprove names as the enclosing unit of each check, in SARIF and `.spark`, and whether spec-file and body-file checks of one package are distinguishable. Store the package-to-elaboration-node mapping (`P'Elab_Spec` / `P'Elab_Body`; Entry_Point algorithm) in the confirmations block.

### B. GNATprove query-file retention and `--report=statistics`

- **Documentation.** `--debug-save-vcs` keeps the intermediate prover files instead of deleting them, and `--report=statistics` adds prover, timing, and step information ([Command Line Invocation, SPARK UG](https://docs.adacore.com/spark2014-docs/html/ug/en/appendix/command_line_invocation.html)). (The requirements' shorthand "`-d` switch" is the debug/save-VCS family; the adapter uses `--debug-save-vcs`.)
- **Uncertain.** The on-disk location, naming, and dialect of the saved VCs per prover for the pinned version; whether every tried prover's query is emitted.
- **Experiment.** Run a fixture with `--debug-save-vcs --report=statistics`, record the saved-file path pattern and the per-goal/per-prover mapping into the confirmations block. These files feed query replay (item O), not a generic SMT-LIB splitter.

### C. SPARK default prover set, proof level, and parallel-prover non-determinism (Req 7.5–6, Decision 72; Introduction)

- **Documentation.** `--level=0 ≡ --prover=cvc5`; `--level=1..4 ≡ --prover=cvc5,z3,altergo` with growing limits; an explicit `--prover` overrides `--level`. The bundled provers are Alt-Ergo, Colibri, cvc5, Z3 ([How to Run GNATprove / Alternative Provers, SPARK UG](https://docs.adacore.com/spark2014-docs/html/ug/en/appendix/alternative_provers.html)). With `-j` above 1 and several provers, provers may run in parallel on one goal and the first success interrupts the others ([How to Run GNATprove, SPARK UG]).
- **Uncertain.** The declared prover set (a Prover_Settings choice) and whether Colibri participates.
- **Experiment.** Confirm the effective set with `--report=provers` on a fixture; record it as the SPARK Primary_Condition Solver set (Requirement 7 criterion 6). Because the study sets explicit `--prover` and `--steps`, the Goal_Outcome is deterministic, but under parallel provers the proving Solver and the per-Solver CPU split vary between runs; the adapter records the proving Solver per goal (from the `.spark`/SARIF prover field) and the Metric_Collector notes that per-Solver times carry this non-determinism (CPU-time algorithm). The confirmations block records the Solver set.

### D. Why3 driver acceptance of Verus's pinned Z3 (Z3_Only_Condition; Req 7.7–8, Decision 73)

- **Documentation.** Verus pins a specific Z3 downloaded by its `get-z3.sh`. GNATprove does not read the user's `.why3.conf`; a configuration is passed with `--why3-conf`, and the bundled altergo/colibri/cvc5/z3 definitions cannot be replaced, though other provers can be added ([Alternative Provers, SPARK UG](https://docs.adacore.com/spark2014-docs/html/ug/en/appendix/alternative_provers.html)). Why3 validates prover versions against its detection data.
- **Uncertain.** Whether the pinned GNATprove's Why3 accepts Verus's exact pinned Z3 as an added prover, and whether results are sound when it does.
- **Experiment.** Install Verus's pinned Z3 into the SPARK image, generate a `--why3-conf`, and attempt a fixture proof with that Z3 as an added prover. If accepted and sound, the Z3_Only_Condition uses Verus's Z3 (Requirement 7 criterion 7); otherwise the Z3 bundled with GNATprove (criterion 8). The Run_Record records both Z3 versions and which was used (Requirement 16 criterion 3). Result is a confirmations-block flag.

### E. Verus result granularity for functions and goal attribution (Req 11.20–21, 11.22–24, Decision 228)

- **Documentation.** Verus prints `verification results:: N verified, M errors`; `--output-json` emits `verification-results` (`verified`, `errors`, `success`, `is-verifying-entire-crate`), a `func-details` map per function (with obligation and failed proof-note sets), and `times-ms` with a per-function `function-breakdown` ([verus `main.rs`](https://github.com/verus-lang/verus/blob/main/source/rust_verify/src/main.rs); [verus `verifier.rs`](https://github.com/verus-lang/verus/blob/main/source/rust_verify/src/verifier.rs)). By default Verus verifies code inside the `verus!` macro and ignores code outside it ([Verus guide, verus! macro](https://verus-lang.github.io/verus/guide/verus_macro_intro.html)).
- **Uncertain.** Exact field nesting on the pinned version; the mapping of Verus function paths to the Proof_Goal "enclosing function" and to call-graph nodes.
- **Experiment.** Run a fixture with `--output-json` and record the per-function success mapping and the function-path form. The within-Tool Verus unit is the fully proved function counted from this result (Requirement 11 criterion 21); the cross-Tool unit is the Entry_Point computed from the call graph (Entry_Point algorithm). The set of functions Verus reports supplies the "analyzed" set for the coverage check (item M). *Module-level obligations:* on fixtures with module-level items that may carry obligations (exec `const` and `static` initializers, trait impls, type-invariant declarations, `broadcast` groups), check whether Verus reports any obligation or error that `func-details` does not attribute to a function. If it does, enable the implicit module-level call-graph node and record its attribution form (Entry_Point algorithm); if not, record that no such node is needed. Store the schema and this flag in the confirmations block.

### F. GNATprove data/flow dependency categories (Req 12.5–6, Decision 114)

- **Documentation.** The `gnatprove.out` summary table lists **Data Dependencies** and **Flow Dependencies** as separate rows, alongside Initialization, Non-Aliasing, Run-time Checks, Assertions, Functional Contracts, LSP Verification, Termination, Concurrency; the Flow column counts checks proved by flow analysis ([How to View GNATprove Output, SPARK UG](https://docs.adacore.com/spark2014-docs/html/ug/en/source/how_to_view_gnatprove_output.html)).
- **Uncertain.** Whether the pinned version keeps the two as separate rows (format has varied).
- **Experiment.** Confirm on a fixture with data and flow contracts; set the check-kind→category map to two categories if separate, one if merged (Requirement 12 criteria 5–6). Current documentation points to two. Flow checks have no Solver, so their per-goal category comes from the flow check kind, not from a prover (per-goal category algorithm).

### G. Verus Z3 as a separate process (Solver CPU time; Req 13.6, Decision 117)

- **Documentation.** Verus launches the solver as a child process (`std::process::Command::new(...)`, Z3 with `-smt2 -in`) and `--output-json` reports per-function SMT time ([verus `smt_process.rs`](https://github.com/verus-lang/verus/blob/main/source/air/src/smt_process.rs); [verus `main.rs`](https://github.com/verus-lang/verus/blob/main/source/rust_verify/src/main.rs)).
- **Uncertain.** Whether OS process-tree accounting of the Z3 child or Verus's reported SMT time is the better source, and their agreement.
- **Experiment.** Measure the Z3 child's CPU via the OS and compare to Verus's reported SMT time on fixtures; record Solver CPU per Requirement 13 criterion 6 and the chosen source. Because Z3 is a separate process, Verus Solver CPU time **is** measurable; the confirmations block sets this available.

### H. Verus per-assertion results for Runtime_Check_Goals (Req 18.12–13, Decision 126)

- **Documentation.** `--multiple-errors` controls how many errors per function are reported; `func-details` carries obligation/failed proof-note sets, and `--output-json` reports per-function success, but there is no documented per-assertion "proved" inventory ([verus `config.rs`](https://github.com/verus-lang/verus/blob/main/source/rust_verify/src/config.rs); [verus `verifier.rs`](https://github.com/verus-lang/verus/blob/main/source/rust_verify/src/verifier.rs)).
- **Uncertain.** Whether the pinned version can enumerate every runtime-check obligation (overflow, bounds, unwrap) with a proved/failed status.
- **Experiment.** Run fixtures with known overflow/bounds/unwrap obligations under `--output-json --multiple-errors=<n>`. If individual obligations are enumerable with status, record Verus Runtime_Check_Goal totals (Requirement 18 criterion 12); else record not available and fall back to the fully-proved-function rate (criterion 13, Decision 126). Availability flag in the confirmations block.

### I. Formatter determinism (Req 14.5; Decision 119)

- **Documentation.** `gnatformat` is an in-place Ada formatter with `--pipe` to stdout and `--check`; `gnatpp` is the alternative. `verusfmt` formats inside the `verus!` macro (and runs rustfmt outside), built on a PEG parser and a Wadler-style printer ([verusfmt README](https://github.com/verus-lang/verusfmt)).
- **Uncertain.** Idempotence and cross-run stability of each pinned formatter on the study's code.
- **Experiment.** For each pinned formatter, assert idempotence (`format(format(x)) == format(x)`) and byte-identical determinism over fixtures and over every accepted Translation at Corpus_Freeze, using `--check`/`--pipe` to avoid touching the repo. This is a **Corpus_Freeze check**, not a property test (it exercises an external binary over fixed inputs); any file where idempotence fails blocks Corpus_Freeze and is reported. The formatter now affects only line counting (Decision 226), so a formatter change cannot alter a Specification_Hash. The pinned formatter choice is a confirmations-block value.

### J. Candidate Escape_Hatch constructs on pinned versions (Req 15.19–21, Decision 42)

- **Documentation.** SPARK provides `Annotate => (GNATprove, Skip_Proof)` and `Skip_Flow_And_Proof` to skip analysis; `pragma Assume`, `Annotate (GNATprove, False_Positive|Intentional)`, `SPARK_Mode => Off`, and importing a body are ways a check is accepted without proof ([SPARK UG]; [AdaCore gnatprove skill](https://github.com/AdaCore/skills/blob/main/plugins/adacore/skills/gnatprove/SKILL.md)). Verus's `--no-cheating` rejects exactly `assume`, `admit`, `external_body`, and `assume_specification` plus options that skip or weaken checks; `external`, `external_fn_specification`, `external_type_specification`, `exec_allows_no_decreases_clause` and similar are trusting ([verus `config.rs`](https://github.com/verus-lang/verus/blob/main/source/rust_verify/src/config.rs); [Verus attribute reference](https://verus-lang.github.io/verus/guide/reference-attributes.html)).
- **Uncertain.** Whether each candidate exists and has claim-without-proof effect on the pinned versions.
- **Experiment.** For each candidate, build a fixture whose false check is accepted only because of the construct; confirm the pinned Tool accepts it without proof. Confirmed constructs enter the default Escape_Hatch_List as separate kinds (Requirement 15 criterion 21); `--no-cheating` is a useful oracle for the Verus set. The list is versioned and reviewed by one reviewer per community against each pinned Tool version (Requirement 15 criterion 23).

### K. Exit-status probing (Req 8.7, Decision 87)

- **Documentation.** For GNATprove a success exit does not mean all checks proved — results must be read from the summary/`.spark` output, and an unanalyzed unit can look green ([AdaCore gnatprove skill](https://github.com/AdaCore/skills/blob/main/plugins/adacore/skills/gnatprove/SKILL.md)). Verus exits non-zero when verification finds errors ([verus `main.rs`](https://github.com/verus-lang/verus/blob/main/source/rust_verify/src/main.rs)).
- **Uncertain.** The exact exit codes each pinned Tool returns for success, unproved goals, and tool errors; whether `--checks-as-errors=on` changes GNATprove's status (item GNATprove invocation).
- **Experiment.** Drive each pinned Tool through fully-proved, unproved, and tool-error fixtures; record the observed statuses in the exit-status→class map (Requirement 8 criterion 7). Task_Outcome is derived from parsed goal results (Requirement 11), with the exit-status class recorded as an independent datum.

### L. Specification-element parsers (Req 1.16, 1.26, 21.2; Decisions 226 and 234)

- **Documentation.** Libadalang parses and resolves Ada; `p_unique_identifying_name` includes the parameter-type profile for subprograms, which disambiguates overloads ([Libadalang Python API](https://docs.adacore.com/live/wave/libadalang/html/libadalang_ug/python_api_ref.html)). Verus parses the `verus!` macro contents with `verus_syn`, the `syn` fork it ships ([verus_syn, lib.rs](https://lib.rs/crates/verus_syn)).
- **Design rule.** The helpers serialize complete semantics-bearing definitions from parsed tokens or AST nodes, never source-text regular expressions. The Verus helper includes verification-relevant visibility and modifiers, name, generics, parameter and result types, `requires`, `ensures`, and `decreases` clauses, and the complete spec-function or predicate body/expression; a type-invariant element includes its complete invariant expression. The Libadalang helper includes the complete defining expression or contract expression of each SPARK expression function, predicate, contract, and type invariant, plus the signature or type information needed to interpret it. The helper-output schema rejects signature-only elements through `incomplete_semantics`. Only the exclusions in Decisions 226 and 234 are permitted.
- **Uncertain.** The exact element-kind taxonomy and qualified-name form for Verus items (module path plus impl/trait context) on the pinned `verus_syn`; whether Libadalang resolves every overload profile and full defining-expression node the Corpus uses.
- **Experiment.** On the pinned versions, extract Specification_Elements from fixtures and confirm: qualified names are unique across overloads (Ada profile; Verus module+impl/trait path); element kinds cover signatures, contracts, spec functions, predicates, and type invariants; complete semantics-bearing streams contain the required bodies, expressions, clauses, generics, types, and verification-relevant modifiers; changing Verus `{ 1 }` to `{ 2 }` and the equivalent SPARK defining expression changes the Element_Hash; and comments, whitespace, and Ada case-only changes retain their documented invariance. Store the parser identity and version, the element-kind map, and evidence hashes in the confirmations block. These native/image results remain environment-gated and are not inferred from local unit tests. A Translation that cannot be parsed or completely serialized is rejected at Corpus acceptance (Requirement 1 criterion 26).

### M. Analysis-coverage reading (Req 15.7–11, 15.26; Decision 227)

- **Documentation.** GNATprove's `gnatprove.out` states which units were analyzed, whether the analysis of a unit was incomplete because of errors, and which subprograms of those units were analyzed. GNATprove stops at a unit that contains an error unless `-k` is given ([How to View GNATprove Output, SPARK UG, 7.2.2 and 7.2.5](https://docs.adacore.com/spark2014-docs/html/ug/en/source/how_to_view_gnatprove_output.html)). A unit outside the analysis closure, or under `SPARK_Mode => Off`, is not analyzed. Verus reports per-function results, and code outside every `verus!` macro is not verified ([Verus guide](https://verus-lang.github.io/verus/guide/verus_macro_intro.html)).
- **Uncertain.** The exact field that marks "analyzed" per subprogram, and the exact form of the per-unit "incomplete because of errors" status, on the pinned GNATprove; how the Verus per-function set aligns with the parser's executable-unit set.
- **Experiment.** On fixtures with a deliberately unanalyzed subprogram (SPARK) and an exec item outside `verus!` (Verus), confirm the coverage reading finds them, that an inside-`SPARK_Mode => Off` unit is correctly excluded as already in a span, and that `--output-json` per-function results enumerate the analyzed Verus functions. Add a SPARK fixture with two units, one of which contains an error (for example an ownership-checking error), run it with `-k`, and confirm that: the other unit is still analyzed; `gnatprove.out` marks the erroneous unit's analysis as incomplete because of errors; the per-unit status and the per-subprogram analyzed list can be read from `gnatprove.out` and cross-checked in `.spark`/SARIF; and every subprogram of the incomplete unit is recorded as an unanalyzed-unit occurrence. Record the "analyzed" field map and the per-unit status field in the confirmations block.

### N. Verus query capture and splitting (Req 27.4–6, 35.3; item: Verus `--log-all`)

- **Documentation.** `--log smt` logs the SMT queries and `--log smt-transcript` logs the full solver transcript; `--log-all` additionally logs VIR/AIR and more. Log files use the `.smt2` / `.smt_transcript` suffixes in the log directory ([verus `config.rs`](https://github.com/verus-lang/verus/blob/main/source/rust_verify/src/config.rs)). The `.smt2` log is an incremental script with `push`/`pop` and several `check-sat` commands.
- **Design decision.** Use `--log smt` (and `--log smt-transcript` for solver responses), not `--log-all`, which wastes storage. Because the log is incremental, a **splitter** (as Mariposa does for multi-`check-sat` files; [Mariposa repo](https://github.com/secure-foundations/mariposa)) produces one standalone query per `check-sat`, each carrying the needed prelude and options, keyed to the Verus function/query. Each standalone query is the base for the Query_Mutation kinds and is replayed against the same Z3 with the same options Verus used — including Verus's rlimit scaling to the Z3 `rlimit` option (`RLIMIT_PER_SECOND_Z3`; [verus `verifier.rs`](https://github.com/verus-lang/verus/blob/main/source/rust_verify/src/verifier.rs)).
- **Uncertain.** The exact prelude/option lines the pinned Verus emits per query, and the function/query keying in the log file names.
- **Experiment.** Capture `--log smt` on fixtures, split per `check-sat`, replay each standalone query and confirm it reproduces Verus's result within the same limits; record the split rule, the option set, and the rlimit scaling in the confirmations block.

### O. SPARK query replay (Req 27.6, 29.16; Decision 232)

- **Documentation.** GNATprove's Why3 drivers write a different file per prover and a different command line per prover; the detection data gives, for example, Z3 `-smt2 ... smt.random_seed=N rlimit=S`, cvc5 `--stats-internal --rlimit=S`, Colibri `--max-steps`, and Alt-Ergo `--steps-bound` ([AdaCore Why3 `provers-detection-data.conf`](https://github.com/AdaCore/why3/blob/master/share/provers-detection-data.conf)). The Alt-Ergo driver's printer is either the native `alt-ergo` format or a polymorphic SMT-LIB dialect (`.psmt2`, `smtv2.6par`) depending on the driver, not plain SMT-LIB like the Z3/cvc5/Colibri drivers ([AdaCore Why3 drivers](https://github.com/AdaCore/why3/tree/master/drivers)).
- **Design decision.** Replay records the exact per-prover command line and per-prover step/resource limits from the base run (from `--debug-save-vcs`/`--debug` output, item B) and replays each saved query with them. Because Alt-Ergo probably receives a non-SMT-LIB (or polymorphic SMT-LIB) format, Decision 232 applies: the confirmations block records, per Solver, the query format and seed support; where the format is not SMT-LIB the symbol-renaming and assertion-shuffling Query_Mutations do not apply to that Solver, and the seed-change kind applies only where the Solver accepts a seed (item P). "A goal passes if any applicable Solver proves it" (Requirement 29 criterion 16) means, on replay, that for each goal the mutated (or default-seed) query is sent to every applicable Solver and the goal passes if at least one returns unsat within the base limits; excluded Solvers are recorded per goal (Requirement 27 criterion 13).
- **Uncertain.** The exact saved-query dialect per prover on the pinned GNATprove, and whether Alt-Ergo's format on that version is native or polymorphic SMT-LIB.
- **Experiment.** For each bundled prover, save the query, record its command line and limits, and replay; record format and seed support per Solver in the confirmations block.

### P. Solver query formats and seed support (Req 27.7–8, 27.13, 29.16; Decision 232)

- **Documentation.** Z3 under Why3 takes `smt.random_seed`/`sat.random_seed` (seed-capable); cvc5 takes `--seed`/`--sat-random-seed` ([cvc5 options](https://cvc5.github.io/docs/latest/options.html)); Colibri is driven with `--max-steps` and no obvious seed; Alt-Ergo is driven with `--steps-bound` and no seed exposed through the Why3 command ([AdaCore Why3 `provers-detection-data.conf`](https://github.com/AdaCore/why3/blob/master/share/provers-detection-data.conf)). Verus's Z3 takes `smt.random_seed` via `--smt-option` ([verus `config.rs`](https://github.com/verus-lang/verus/blob/main/source/rust_verify/src/config.rs)).
- **Uncertain.** Whether Alt-Ergo on the pinned version accepts a seed, and the exact format it receives.
- **Experiment.** For each Solver in the SPARK Primary set and the Verus Z3, confirm the query format (SMT-LIB or other) and whether it accepts a seed; record both facts per Solver in the confirmations block, which Requirement 27 criteria 7–8 and Requirement 29 criterion 16 read to decide which Query_Mutation kinds apply.

### Adapter shape

Both adapters expose the same `ToolAdapter` surface; everything version-specific is read from the confirmations block, parsed into a common `ToolRunResult { goals[], category_source, per_goal_prover, times, per_function[], analyzed_units, call_graph, raw_artifact_paths{}, effective_settings, versions }`. No adapter branches on a hard-coded tool version; adding a newly pinned version is a configuration change plus a re-run of the confirmation experiments. Baseline builders (C via the GCC that ships with GNAT; plain Rust via the rustc in the Verus image; Decision 68) implement only compile + Test_Vector/Performance execution and expose `versions`/`flags`.

## Correctness Properties

*A property is a characteristic or behavior that should hold true across all valid executions of a system — essentially, a formal statement about what the system should do. Properties serve as the bridge between human-readable specifications and machine-verifiable correctness guarantees.*

This Harness suits property-based testing because its core is pure, input-driven logic over large input spaces: hashing and normalization, line/goal classification, call-graph attribution, coverage checking, gate evaluation, scope-aware mutation, statistics, serialization, and the append-only/content-addressed stores. The requirements state many characteristics explicitly as invariants, round trips, determinism, idempotence, and monotonicity; those are the properties below. Environment preconditions, tool-output parsing, exit-status probing, and per-rule exclusion messages are not properties (they are integration/example/Corpus tests; see Testing Strategy), because their behavior either does not vary meaningfully with generated input or exercises external tools.

Each property is validated by a single property-based test (Hypothesis, DD2) with a minimum of 100 iterations, tagged with the feature and the property's number and text. Generators produce structured goal lists, call graphs, classified source lines with escape spans, record trees, mutation parameters, patches, enrollment sequences, and numeric samples; `@example` pins any counterexample. Properties 6 and 20 run their parser/mutation logic in-process on generated fixtures, with no container per example.

### Property 1: Goal-count sum invariant

*For all* Run_Records of Verification_Runs, the recorded total number of Proof_Goals equals the sum of the Proof_Goal counts over the four Goal_Outcomes (proved, unproved, error, timeout) plus the number of Proof_Goals with an unmapped goal status.

**Validates: Requirements 11.13, 11.14**

### Property 2: Category-count marginal invariant

*For all* Run_Records with goal results, and for each Goal_Outcome, the sum of the Goal_Category counts over all categories (including not available) equals the number of Proof_Goals with that Goal_Outcome.

**Validates: Requirements 12.3, 12.9**

### Property 3: Solver time is bounded by total time

*For all* Timed_Runs in which both the Solver CPU time and the total CPU time are available, the recorded Solver CPU time is less than or equal to the recorded total CPU time.

**Validates: Requirements 13.5, 13.6, 13.12**

### Property 4: Line-count sum invariant and single assignment

*For all* Run_Records whose line counts are available, each counted line is assigned to exactly one of the five Line_Categories, and the sum of the line counts over the five categories equals the total number of counted lines.

**Validates: Requirements 14.7, 14.8, 14.13**

### Property 5: Escape-hatch lines are trusted lines

*For all* Run_Records whose line counts are available, every line within the span of a recorded Escape_Hatch occurrence is a counted line in the trusted escape hatch Line_Category.

**Validates: Requirements 14.9, 14.16**

### Property 6: Complete Element_Hash and Specification_Hash are invariant under comments and whitespace but sensitive to semantic changes

*For all* Translations and all edits that only add, remove, or alter comments or whitespace, every Element_Hash and the Specification_Hash are unchanged; and *for all* edits that change any included semantics-bearing token of a frozen Specification_Element, including a Verus spec-function body from `{ 1 }` to `{ 2 }`, a predicate or type-invariant expression, a contract clause, a generic or type, a verification-relevant modifier, or the equivalent SPARK defining or contract expression, that element's Element_Hash and the Specification_Hash change. The freeze check therefore fails exactly when a frozen element is missing or its complete semantics-bearing canonical token sequence changed, comparing frozen elements only; signature-only hashes do not satisfy this property.

**Validates: Requirements 1.16, 1.17, 21.2, 21.5, 21.7**

### Property 7: Element_Hash is invariant under Ada identifier case changes

*For all* SPARK Translations and all edits that only change the letter case of identifiers or reserved words, every Element_Hash is unchanged, because the canonical token sequence case-folds Ada identifiers and reserved words while keeping string and character literals as written (Decision 226).

**Validates: Requirements 1.16**

### Property 8: Task_Outcome derivation is total and single-valued

*For all* combinations of the outcome-incomplete flag, the goal-results state (has results, no results, partial), the termination cause, and whether every reported Proof_Goal is proved, the Task_Outcome derivation returns exactly one value, matching the decision table: unset when outcome-incomplete; not verified for no or partial results; fully verified when completed with all goals proved (including zero goals, which is additionally flagged); partially verified otherwise.

**Validates: Requirements 11.15, 11.16, 11.17, 11.18, 11.19**

### Property 9: Results_Store is append-only and read-stable

*For all* sequences of appends followed by modify or delete attempts, every modify or delete is rejected and leaves the targeted record unchanged, and every read returns field values identical to those written, including after a restart of the store service.

**Validates: Requirements 34.2, 34.11, 34.15**

### Property 10: Record hash chain and chain-head anchoring detect tampering

*For all* sequences of appended records the hash chain verifies and the signed chain-head checkpoint matches the head record; and *for all* single-record content tamperings, chain verification reports an integrity error identifying the first tampered record, and any wholesale rechaining that changes the head is detected because the recomputed head no longer matches the researcher-signed checkpoint.

**Validates: Requirements 34.12, 34.13, 34.14**

### Property 11: Artifact content-hash round trip and deduplication

*For all* stored artifacts, the content hash recomputed on retrieval equals the recorded content hash; *for all* tampered artifact contents, retrieval reports an integrity error and does not return the content as valid; and *for all* pairs of artifact entries with identical content, the content is stored once and both entries reference the single copy.

**Validates: Requirements 35.6, 35.9, 35.12, 35.13**

### Property 12: Gate_Decision determinism

*For all* Run_Records evaluated twice with identical gate inputs (Corpus version, Harness_Configuration commit, Escape_Hatch_List version, Line_Classification_Rules version, and referenced Manual, correction, and derived records), the two evaluations produce the same Eligible status, the same exclusion reasons, and the same exclusion classes.

**Validates: Requirements 26.4**

### Property 13: Gate_Decision idempotence

*For all* Run_Records, re-evaluating with inputs unchanged from the most recently recorded Gate_Decision appends no new Gate_Decision.

**Validates: Requirements 26.10**

### Property 14: Eligibility equals absence of exclusion reasons

*For all* Gate_Decisions, the Run_Record is marked Eligible if and only if the Gate_Decision lists no exclusion reason of class invalid, unscored, or flagged.

**Validates: Requirements 26.2**

### Property 15: Not_Gated is never Eligible

*For all* Run_Records, a Run_Record for which the Results_Store holds no Gate_Decision is Not_Gated and is never reported Eligible, and eligibility is always read from the most recently recorded Gate_Decision that references the Run_Record.

**Validates: Requirements 26.7, 37.5**

### Property 16: JSON export round trip

*For all* exported records, parsing the JSON export yields every field with a value and type equal to those in the Results_Store, and a field absent in the Results_Store remains absent; because times are integer milliseconds and statistics are decimal strings, no value is lost to binary floating point.

**Validates: Requirements 36.12**

### Property 17: CSV export round trip

*For all* exported records, parsing the CSV export together with its child files yields, for each column the schema version declares for the record type, a value equal to the value in the Results_Store, and keeps an absent value distinguishable from an empty string.

**Validates: Requirements 36.13**

### Property 18: Export determinism

*For all* sets of records, producing the export twice with the same view, filters, and Harness version yields content identical apart from the generation timestamp.

**Validates: Requirements 36.10**

### Property 19: Mutation regeneration determinism

*For all* Source_Mutation and Query_Mutation runs, applying the Mutation parameters recorded in the Run_Record to the Reference_Solution_Version or to the saved SMT-LIB queries of the base Run_Record produces mutated sources or queries byte-identical to those stored in the Artifact_Archive for the original Mutated_Run.

**Validates: Requirements 27.14**

### Property 20: Identifier renaming is invertible and binding-preserving

*For all* identifier-renaming Source_Mutations, applying the inverse of the recorded renaming map to the mutant yields the original Solution_Version under formatting-independent token comparison, and the resolved binding graph of the mutant equals the resolved binding graph of the original under the renaming map, so no reference is left bound to a renamed-away declaration and no new capture is introduced.

**Validates: Requirements 28.2, 27.14**

### Property 21: Metric re-derivation determinism

*For all* Run_Records, re-deriving every automatically collected metric from the archived Raw_Artifacts, the Solution_Version, and the recorded configuration versions with the recorded Metric_Collector version produces values identical to the recorded values, exactly, because every time is an integer and every statistic a fixed-precision decimal string.

**Validates: Requirements 40.1, 40.5**

### Property 22: Effort_Proxy re-derivation from records only

*For all* Participant, Task, and Tool combinations, re-deriving the Effort_Proxies from the Task_Start_Events, Invocation_Records, commits, and the Verification_Runs on those commits reproduces the recorded Effort_Proxies without invoking any Tool or Solver.

**Validates: Requirements 17.1, 40.2**

### Property 23: Iteration count equals source-change count

*For all* Invocation_Record sequences for one Participant, Task, and Tool up to the first fully verified commit, the recorded iteration count equals the number of invocations whose checked-source hash differs from the previous invocation's, counting the first invocation as an iteration.

**Validates: Requirements 17.7, 17.8**

### Property 24: Active time never exceeds calendar time

*For all* Participant, Task, and Tool combinations that reached a first fully verified commit, the recorded active time is between zero and the recorded calendar time inclusive, because active time removes only non-negative idle gaps that lie within the calendar interval.

**Validates: Requirements 17.9, 17.10**

### Property 25: Track_Report determinism

*For all* sets of records, regenerating a Track_Report from the same records and the same Harness version yields content identical apart from the generation timestamp.

**Validates: Requirements 37.11**

### Property 26: Reproduction comparison reflexivity and sensitivity

*For all* recorded run outcomes, the reproduction comparator reports "matches" when the reproduced outcomes equal the recorded outcomes under the run-kind match rule, and reports "differs" — listing each differing Proof_Goal and each goal present in only one run — when any outcome differs.

**Validates: Requirements 39.6, 39.7, 39.9**

### Property 27: Corpus rejection leaves the Corpus unchanged

*For all* submitted Task definitions that fail any validation check — a missing or empty required field, a disallowed value, or a Translation the parser cannot extract — the Corpus is rejected without change and every failing field or file is reported, so a rejected submission never partially mutates the Corpus.

**Validates: Requirements 1.20, 1.23, 1.26, 2.8, 3.17**

### Property 28: Stability_Rate is a proportion of counted runs

*For all* Task, Tool, and Mutation family combinations with at least one counted Mutated_Run, the Stability_Rate lies in the closed interval from zero to one and equals the number of passing Mutated_Runs divided by the number counted, and the number counted equals the number passing plus the number failing among counted runs; with no counted run, the Stability_Rate is not available.

**Validates: Requirements 29.5, 29.6, 29.8, 29.9**

### Property 29: Broken_Goal kinds partition the matched and unmatched goals

*For all* Change_Requests whose Pre_Repair_Verification_Run and pre-change Verification_Run both have goal results, every pre-change goal is either matched or recorded removed, every post-change goal is either matched or recorded added, the three Broken_Goal kinds (previously proved goals that broke, goals added, goals removed) are disjoint, and each matched post-change goal counts as broken exactly when its matched pre-change goal was proved and it is not.

**Validates: Requirements 31.3, 11.12**

### Property 30: Change-Request goal matching is one-to-one

*For all* Change_Request patches and all pre-change and post-change goal sets, the matching maps each pre-change goal to at most one post-change goal and each post-change goal to at most one pre-change goal, whether the goal lies outside or inside a changed hunk.

**Validates: Requirements 11.9, 11.10, 11.11, 11.12**

### Property 31: Median lies within range and statistics are order-invariant

*For all* non-empty sets of completed repetition times, the computed median lies between the minimum and the maximum inclusive, the interquartile range is non-negative, and permuting the input order leaves the median, interquartile range, minimum, and maximum unchanged.

**Validates: Requirements 33.2, 33.3, 29.11**

### Property 32: Latin-square scheme assignment stays balanced

*For all* counterbalancing schemes whose entry sequence lists every (Tool-order × Task-set cell, Latin-square order) pair once and covers the 4 cells in every 4 consecutive entries, and *for all* sequences of Novice_Arm enrollments assigned round-robin over that sequence, at enrollment close the difference between the largest and smallest per-entry assignment count is at most one, and the difference between the largest and smallest per-cell assignment count is at most one.

**Validates: Requirements 25.3, 25.13**

### Property 33: Reference_Solution_Version is the last Eligible fully verified commit

*For all* ended non-Repair Work_Periods in which every Primary_Condition Verification_Run on a commit has a Gate_Decision, the recorded Reference_Solution_Version is the last commit of the Work_Period whose Primary_Condition Verification_Run is fully verified with an Eligible Run_Record, and is recorded as none exactly when no such commit exists (model-based against an independent scan of the commits).

**Validates: Requirements 26.19, 26.20**

### Property 34: Entry_Point fully-proved is monotone in proved goals

*For all* Verification_Runs with a fixed call graph and declared Entry_Points, changing any Proof_Goal's outcome from not-proved to proved never changes a fully proved Entry_Point into not fully proved, and the count of fully proved Entry_Points is non-decreasing as more goals become proved.

**Validates: Requirements 11.27**

### Property 35: Coverage check never reports a unit inside an Escape_Hatch span

*For all* Verification_Runs that complete with goal results, no executable unit whose first and last lines both lie within the first and last lines of a recorded Escape_Hatch occurrence is reported as an unanalyzed-unit or code-outside-`verus!` occurrence by the analysis-coverage check.

**Validates: Requirements 15.7**

## Error Handling

The Harness treats "something went wrong" as data to record, not an exception to swallow. There are five handling regimes, each mapped to a record type and a downstream consequence.

### Refusals (preconditions fail before any Tool runs)

When a run or invocation cannot start because a scored manifest or native ARM64 image is missing or mismatched, controller power/thermal/load policy fails, the guest is not native ARM64, VM exclusivity or cgroup/cpuset enforcement fails, network isolation cannot be established (Req 5.17), configuration is dirty, or another declared precondition fails, the Runner refuses before executing a scientific process and appends a Refusal_Log entry. A refusal is not a run and does not count as effort.

### Incompleteness markers (the run ran but some datum is missing)

Markers are decided during collection and written into the single Run_Record at creation; a stored Run_Record is never edited to add one (Req 35.7, Decision 209). Their gate consequences (Decision 138) are:

| Marker | Set when | Gate consequence |
|---|---|---|
| outcome-incomplete | unmapped goal status or unrecognized category label (Req 11.3, 12.10) | invalid, unless a derived record clears it (Req 26.11) |
| escape-hatch-incomplete | a list unreadable, a file unscanned, or analysis coverage undeterminable (Req 15.10, 15.16) | invalid (Req 24.10) |
| environment-incomplete | a required env field missing, or a dir changed mid-run (Req 16.9–10) | invalid (Req 23.9) |
| artifact-incomplete | an expected artifact kind not fully stored (Req 35.7) | invalid only if the kind is needed for re-derivation/reproduction (Req 26.12); else metric-only |
| timing-incomplete | a required time (incl. Solver CPU when unattributable) undeterminable (Req 13.11) | affected metric not available only (Req 26.13) |
| line-count-incomplete | rules missing or a line unclassifiable (Req 14.14–15) | affected metric not available only (Req 26.13) |

Re-derivation can clear outcome-incomplete when a later goal-status mapping covers the reported statuses: the re-derived values (including Entry_Point results) are a new derived record, and the Gate re-evaluates using the newest derived record (Req 11.26, 40.9).

### Gate exclusion classes (the run is complete but not comparable)

The Gate records, never deletes: **invalid** (freeze/environment/settings violations, disqualifying markers, a missing Escape_Hatch occurrence record (Req 24.11), an in-source limit over its cap (Req 23.5), a mutated specification that does not match its recorded Mutation (Req 28.8, 28.13), an unapproved commit (Req 23.8), or an uncompletable check (Req 26.14, Decision 139)), **unscored** (no accepted sign-off (Req 20.21), superseded specification (Req 20.23), an unsigned changed Change_Request specification (Req 30.10), or failing/not-run/no-recorded-result Test_Vectors (Req 22.7)), and **flagged** (unpermitted or over-limit Escape_Hatches, including an unpermitted unanalyzed-unit or code-outside-`verus!` occurrence (Req 24.3–5)). A flagged or invalid Run_Record and its Gate_Decision are retained unmodified (Req 24.13). A deferred Verification_Run whose per-commit Test_Vector result never arrives is evaluated after a configuration timeout with the missing Test_Vectors treated as "no recorded result" (unscored, Req 22.6–7) and re-evaluated if the result later arrives (Req 26.15).

### Development-profile refusals and invalid evidence

A request outside the development activity allowlist, without a Linux guest or remote Linux worker, without an exact development platform lock, without network isolation, or with an unsupported OCI platform is refused before any process starts. A process that started but produced incomplete or contradictory provenance yields an immutable Run_Record marked environment-incomplete and the mandatory `development-noncomparable` reason. Missing image inputs are structured external prerequisites, not successful runs or confirmations. Development build failure never modifies the separate scored native `linux/arm64` lock or the approved hardware manifest.

### Runner crash recovery

If the Runner stops before appending a Run_Record, there is no partial record. On restart it reconstructs the Run_Record for the started run and appends it once, with end timestamp "not available" and termination cause Runner interruption (Req 8.9, 8.3). The append is the last step and a single authenticated transaction against the service (DD5), so the store never holds a half-written run. A second Run_Record for a run that already has one is rejected by the service and logged (Req 34.11, Decision 207). The Scheduler does not re-queue a scored run after a crash (Scheduling algorithm); reconstruction, not retry, fills the gap.

### Integrity errors

Chain verification runs on the configured interval and on demand; a stored-vs-recomputed `record_hash` mismatch reports an integrity error naming the first offending record (Req 34.13–14). The signed chain-head checkpoint (DD5) additionally catches a wholesale rechaining that leaves per-link hashes self-consistent but moves the head. Artifact retrieval re-hashes content and refuses a blob whose hash does not match, reporting the artifact and its Run_Record (Req 35.13). Re-derivation that finds a missing or hash-mismatched input reports the Run_Record not re-derivable, lists each bad input, and stores no derived record (Req 40.12). Integrity errors are surfaced to operators; they never cause silent data substitution.

## Testing Strategy

The strategy is layered so that pure logic is proven broadly, tool interaction is pinned to reality, and the whole pipeline is exercised end to end before any real participant data is collected.

### Unit tests (examples, edge cases, error conditions)

Example-based tests cover the per-rule behaviors that are not universal: each Corpus validation rejection with its reported fields (Req 1–3), each gate exclusion mapping with its reason and class (Req 20, 23, 24, 28), Manual_Record validation and reviewer/community checks (Req 19, 20), enrollment and counterbalancing checks and the Protocol_Deviation they raise (Req 25), the deferred-Test_Vector timeout path (Req 22), and the refusal-reason assembly with mocked digest/hardware/git/network probes (Req 5, 6, 9, 16). Edge cases: zero-goal fully-verified runs (Req 11.17), partial goal results, flaky Test_Vectors (Req 10.15), not-reached Work_Periods (Req 17.14), restarted Change_Requests (Req 30.8), discarded Source_Mutations (Req 28.3), and incomplete Performance_Runs (Req 33.5). Unit tests are kept to specific scenarios; broad input coverage is the property layer's job.

### Property-based tests (Hypothesis, DD2)

The 35 properties above are each implemented by one Hypothesis test, minimum 100 iterations (raise in CI for the store and gate state machines), tagged with the feature and property text. The append-only store service and the gate use `RuleBasedStateMachine` to generate random append/evaluate/correct/re-evaluate sequences and assert the invariants (append-only, chain integrity and head anchoring, determinism, idempotence, eligibility, Not_Gated). Specification-element hashing (Properties 6, 7) and scope-aware renaming (Property 20) run the actual parser/resolver code in-process when the required native dependency is locally available. The offline-built Verus helper is exercised directly; Libadalang tests remain marker-gated until the native dependency is available. Container and pinned-image confirmation remains in the integration/confirmation phase and is never inferred from a skipped local test. Formatter idempotence is **not** a property test; it is a Corpus_Freeze check over the pinned formatter and every accepted Translation (Tool Adapters I).

### Integration tests against pinned Tool containers (small fixtures)

A handful of tiny fixture Tasks run through the real pinned GNATprove, Verus, baseline, and R/lme4 native `linux/arm64` images in the approved scored Podman VM. Before adapter assertions, integration tests validate the controller probes, guest probes, reviewed hardware-manifest hash, exact-match gate, AC-power/power-mode policy, thermal/load refusal, VM exclusivity, rootful or confirmed delegated cgroups, fixed cpusets, and guest cgroup CPU accounting. The adapter fixtures then validate invocation, output parsing, solver sets, query capture/replay, parser helpers, coverage, escape hatches, exit statuses, and Source_Mutation semantics. These are 1–3 examples each rather than property tests because they exercise external tools and the scored environment. Golden fixtures are re-captured whenever a Tool version, scored image lock, or approved hardware manifest changes.

### Development-profile Task 23 functional suite

On macOS, Task 23 provisions or inspects a Podman Linux guest, runs the guest probe inside Linux, selects the native `linux/arm64` development locks, and executes fixture acceptance, both parser helpers, image probes, and basic functional runs in pinned images. Tests assert that every record is unscored and not Eligible, all timing is `development-noncomparable`, the development report includes the evidence, and no Track_Report or statistical input includes it. Negative cases cover a macOS-local scientific executable, unsupported platform, malformed raw descriptor, missing platform manifest, attempted config-ID fallback, lock/profile mismatch, missing guest fact, emulated amd64 classification, prohibited run kind, missing or hash-mismatched proprietary input, unsafe archive members, unexpected runtime closure, and an attempted confirmation-status change. Image-lock round trips preserve the selected manifest, optional index, local image ID, base manifest, input closure, versions, and platform as distinct fields.

Host-native Libadalang testing is optional. The required Libadalang suite runs inside the pinned SPARK Linux image. When proprietary inputs are unavailable, image-specific cases record the exact external prerequisite and remain blocked; the provider, lock, comparability, provenance, and negative suites still run, and no blocked case is reported as a Tool confirmation.

### Confirmation experiments as a gate on configuration

The Tool Adapter experiments run as a scripted suite against independently built, platform-locked scored native `linux/arm64` images inside the approved Podman/libkrun guest, after an exact match to the reviewed Scored_Hardware_Identity_Manifest. Their results populate the confirmations block and receive the required Tool_Community review. Development-profile artifacts may be fixture inputs or expected-data templates only. The confirmation writer rejects development-profile evidence, emulation, absent manifest digests, missing hardware-manifest evidence, incomplete image closures, failed AC/power/thermal/load checks, or unverified cgroup/cpuset control. Missing SPARK/Libadalang, Verus, Solver, baseline, or R/lme4 inputs remain structured external prerequisites and block only the affected confirmation; the ARM64 architecture does not fabricate those inputs.

### The pilot as an acceptance step

The pilot (Decision 2: one expert per Tool, two novices, one Task per Track) is the end-to-end acceptance test. It exercises enrollment and counterbalancing, participant invocations, commits and scored runs, both Conditions, gating (including the deferred-Test_Vector path), Reference_Solution_Version selection, stability/performance/maintenance fan-out, reports, exports, and single-command reproduction on real tool versions and real hardware. The pilot calibrates every provisional value the capacity model uses (`c`, `t_v`, `t_z`, `t_tv`, the per-launch performance time, mutation discard rates, `R`, time budgets, run-level limits, seed and mutation counts, tolerances, storage estimates) and its data is excluded from Headline_Results by the Study_Phase rule (Decision 230). Acceptance means: every pilot run produced exactly one Run_Record; every Run_Record has a Gate_Decision; the **deterministic** checks match exactly (metric re-derivation (Property 21), mutant regeneration (Property 19), report/export regeneration (Properties 18, 25), and the chain, chain-head, and artifact integrity checks (Properties 10, 11)); and Verification_Run reproduction meets the declared match-rate threshold with every mismatch investigated and recorded (Reproduction algorithm). A mismatch rate above the threshold, or any deterministic-check failure, blocks acceptance.

## Security and Privacy

The study handles human-subject data under ethics approval and informed consent (Decision 9); the design minimizes what the Harness holds and controls who can change the record.

- **The Results_Store service is the write boundary, not a file (DD5).** One process owns the database file and is the only writer; every component appends through an authenticated API over mutual TLS or signed per-component and per-person tokens. The service refuses any write that is not an append, a correction by a Data_Steward, or one of the specific appends a given component is authorized to make. The database engine (SQLite or PostgreSQL) sits behind the service and is never opened directly by any other component, so "append-only" and the hash chain are enforced in one place rather than by convention (Req 34).
- **Chain-head anchoring.** The service periodically signs the current chain-head hash with a researcher-held key and publishes the signed checkpoint outside the store (a signed tag in the Corpus repository, and in the published archive). An attacker with direct storage access who rewrites and re-chains records to hide an edit moves the head; the next checkpoint comparison detects it, so integrity does not rest on access control alone (Req 34.6, Decision 206; Property 10).
- **Least privilege for the Participant_Environment.** Participants can call only the Runner, which dispatches Tool processes into the scored native Linux ARM64 guest. The Participant token can append only invocation/commit records and cannot reach other repositories or the Artifact_Archive. Runs execute with `--network=none` (Req 5.16, Decision 233), so a compromised Solution cannot reach the store or external network.
- **Pseudonymity by construction.** Every Run_Record, Invocation_Record, Manual_Record, Gate_Decision, Enrollment, and Protocol_Deviation refers to a Participant only by anonymized ID (Req 19.14). The identity→pseudonym mapping is kept entirely outside every Harness component (Req 19.15, Decision 9); the Harness has no table, file, or config that can re-identify a Participant. Reviewer IDs are likewise pseudonymous in the researcher-held Reviewer_Registry (Decision 18).
- **Consent and ethics data outside the Harness.** Consent-form and training-materials versions are recorded as opaque version strings in the Participant_Record (Req 19.7); the documents and the ethics file live outside the Harness. The only free text the Harness stores about anything is the rationale of an Expressibility_Judgment, which concerns a Task, not a person (Req 19.9).
- **Authenticated requesters for the Audit_Log and corrections.** Every rejected modify/delete attempt and every correction is logged with the authenticated name of the requesting person or component (Req 34.3, 34.8, Decision 204). Corrections are accepted only from a Data_Steward; others are rejected and logged (Req 34.4, 34.6, Decision 205). Manual re-evaluation records the authenticated researcher and a required reason (Req 26.17).
- **Controller/guest separation is enforced.** The macOS controller may plan, probe, inspect Podman, and dispatch, but every scientific and confirmation executable runs in the pinned native Linux ARM64 image. Controller probes use `system_profiler`, `sw_vers`, `pmset`, and thermal/load sources; guest probes use Linux `/proc`, `/sys`, machine-id, and cgroups. Probe output is strict, secret-free structured data, and missing facts fail closed.
- **Proprietary build inputs remain secret and verified.** SPARK distributions and related proprietary archives are supplied through secret mounts or equivalent ephemeral descriptors after SHA-256 verification. Credentials and payload paths do not appear in command lines, checked manifests, image metadata, or logs. Archive inspection rejects traversal, absolute paths, links, devices, special files, duplicates, and unexpected runtime-closure content before extraction. Development and scored build locks contain hashes and observed versions only.
- **Platform and hardware identity cannot be forged from local state.** Raw OCI descriptors establish selected platform-manifest and optional index digests; local config IDs are diagnostic only. The scored lock requires native `linux/arm64` and remains separate from development and emulated locks. The reviewed Scored_Hardware_Identity_Manifest is canonical and content-hashed; the gate compares every controller, guest, allocation, cgroup, cpuset, power, thermal/load, platform, and image field. A mismatched manifest, active emulation, or macOS-native benchmark process invalidates the run.
- **Publication hygiene.** The publication package holds Raw_Artifacts, record identifiers, hashes, and the signed chain-head checkpoints (Req 35.11); because records are already pseudonymous and carry no identity mapping, the public archive cannot re-identify Participants. Development-confirmation evidence is labelled non-comparable and packaged separately from benchmark results.

## Requirements Issues Found During Design

These notes capture residual interpretations after Decision 236 made the Apple Silicon controller plus native Linux ARM64 Podman guest the scored architecture. The former x86-only confirmation issue is resolved. The remaining items do not block implementation.

1. **Condition recorded `not applicable` vs Requirement 39 criterion 2.** Requirement 8 criterion 2 and Decision 90 record the Condition as not applicable for Performance_Runs and Test_Vector executions, while Requirement 39 criterion 2 lists "the Condition" among the inputs the Reproducer takes from the Run_Record for *all* run kinds. This is consistent only if "not applicable" is itself the recorded value the Reproducer reads; the design treats `condition = n/a` as a first-class recorded value, so reproducing a Performance_Run reads it without contradiction. Flagged in case the requirements intend to scope criterion 2's Condition to Verification/Mutated runs explicitly.
2. **Reduced query-archiving scope: the archiving re-run is a separate run from the scored commit run (Requirement 35 criterion 4 and Requirement 27 criteria 1–2).** Under the reduced scope the SMT-LIB-saving Verification_Run on the Reference_Solution_Version is a *separate* run from the commit's scored Verification_Run, so the two can differ if the environment drifted between them. The amended Requirement 27 now resolves the handling the earlier design flagged: criterion 2 runs mutations only when the candidate base run is Eligible and fully verified, and criterion 18 records "mutation not run" with a reason otherwise. The residual note is only that, under the reduced scope, the base run used for stability is the archiving re-run rather than the scored commit run; the design requires both to be on the same approved commits, and this is now consistent with the requirements.
3. **Approved_Configuration_Log keyed on one repository commit with two directory tree hashes (Requirement 16 criterion 4, Requirement 23 criterion 8, Decision 133).** With a single repository (Decision 70), the Corpus and the Harness_Configuration share one commit but have separate tree hashes, yet Requirement 23 criterion 8 checks "the Corpus commit or the Harness_Configuration commit" as if they were two commits. The design keys each Approved_Configuration_Log entry on a (repository commit, directory, directory tree hash) triple so a change to either directory is independently approvable and independently checkable. Confirm that the Approved_Configuration_Log is intended to approve the two directories independently (the design assumes yes, matching Decision 133's "a version of the Corpus and of the Harness_Configuration").
4. **Times "in seconds with a resolution of one millisecond" (Requirement 13 criterion 7) vs a float-free canonical encoding.** Storing a time as a binary floating-point number of seconds would make the record hash and the JSON/CSV round trips sensitive to float formatting, which breaks the exact re-derivation that Requirement 40 criterion 5 demands. The design stores every time as an integer number of milliseconds (microseconds where sub-millisecond resolution is needed) and renders "seconds" only as a fixed-precision decimal string in reports (DD9). Confirm this reading; it preserves the required resolution without any binary float in a hashed or exported record.
5. **Primary analysis model under-specified for a one-Tool-per-Task-per-novice design (Requirement 37 criterion 22, Decision 3).** Requirement 37 criterion 22 asks for "a mixed-effects model with Participant and Task effects" but does not state whether Tool is a fixed effect, nor how Participant and Task enter, given that each novice does each Task in one Tool only (Decision 3) so Participant and Tool are not crossed within a Task. The design's pre-registered analysis plan fixes this as crossed random effects for Participant and Task with Tool as a fixed effect (a GLMM for binary outcomes), with the paired Wilcoxon/McNemar tests as secondary and the per-Task aggregation and McNemar binary declared in the plan. Confirm that the analysis plan is the intended place to pin these choices.

6. **Package elaboration as an implicit call-graph node (Requirement 11 criteria 22 and 24).** Requirement 11 criterion 22 asks for a call graph with "one node for each subprogram (SPARK) or function (Verus)". GNATprove reports some checks outside any subprogram, in package elaboration code, library-level object initialization, and library-level declarations, and attributes them to the package. Read literally, criterion 24 would then record the Entry_Point metric as not available for most SPARK Solutions, because such a goal "is not a node of the call graph". The design interprets each package's elaboration as an implicit subprogram node, named `P'Elab_Spec` and `P'Elab_Body` after GNAT's elaboration procedures, with edges to whatever the elaboration calls (Entry_Point algorithm). No Entry_Point reaches a library-level elaboration node, so those goals do not affect Entry_Point results; they still count in the Proof_Goal counts and the Task_Outcome. Verus gets an implicit module-level node only if experiment E finds an obligation outside every function. Confirm that this interpretation is intended, or amend criterion 22 to name these nodes.
7. **`config/images.toml` ownership and digest semantics.** The earlier design said the Harness_Configuration held image digests while Task 16 wrote `config/images.toml`, but did not state whether that file was loaded or distinguish a platform manifest from Podman's config image ID. This revision resolves the mismatch: `config/harness.toml` references and hashes the active validated image-lock file; raw OCI descriptors establish manifest identity; local image IDs are non-execution diagnostics; development and scored platforms have separate locks; and alternate-Solver images are per Tool.
8. **Scored VM identity and controlled VM reconfiguration.** Decision 236 resolves the former x86-only final-confirmation restriction. The scored identity is now the reviewed content hash of the controller-plus-guest manifest, not merely a Mac serial, Podman machine name, or image digest. Task 24 may adjust the local Podman VM CPU, RAM, rootful/delegated-cgroup mode, and cpuset before approval, but the change must be reversible and preserve existing images where possible. Any later change to a scored manifest field creates a new Hardware_Class version and triggers the re-run and supersession rules. External SPARK/Libadalang, Verus, Solver, baseline, and R/lme4 closures remain prerequisites; promoting the architecture does not promote incomplete development images.

No contradictions were found that block the design; each item above is resolved by a stated design choice and is listed so the requirements authors can confirm the intent.
