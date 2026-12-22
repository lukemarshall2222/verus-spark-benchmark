// SPDX-License-Identifier: GPL-2.0
/*
 * cgroup-scoped per-executable CPU accumulator.
 *
 * The loader writes one target cgroup-v2 id into target_cgroup. At process
 * exit, sum_exec_runtime is the scheduler's accumulated user-plus-system run
 * time for the task. bpf_d_path identifies the executable by path; kernels
 * that reject bpf_d_path make this optional probe unavailable and the Python
 * loader falls back to taskstats/psacct rather than silently using a weaker
 * total.
 */
#include "vmlinux.h"
#include <bpf/bpf_core_read.h>
#include <bpf/bpf_helpers.h>

#define EXECUTABLE_PATH_LEN 256

struct executable_key {
    char path[EXECUTABLE_PATH_LEN];
};

struct {
    __uint(type, BPF_MAP_TYPE_ARRAY);
    __uint(max_entries, 1);
    __type(key, __u32);
    __type(value, __u64);
} target_cgroup SEC(".maps");

struct {
    __uint(type, BPF_MAP_TYPE_HASH);
    __uint(max_entries, 128);
    __type(key, struct executable_key);
    __type(value, __u64);
} cpu_ns_by_executable SEC(".maps");

SEC("tracepoint/sched/sched_process_exit")
int account_solver_exit(void *context)
{
    __u32 zero = 0;
    __u64 *wanted = bpf_map_lookup_elem(&target_cgroup, &zero);
    __u64 current = bpf_get_current_cgroup_id();
    struct task_struct *task;
    struct file *executable;
    struct path executable_path;
    struct executable_key key = {};
    __u64 runtime_ns;
    __u64 *accumulated;
    long path_length;

    if (!wanted || current != *wanted)
        return 0;

    task = (struct task_struct *)bpf_get_current_task_btf();
    executable = BPF_CORE_READ(task, mm, exe_file);
    if (!executable)
        return 0;
    executable_path = BPF_CORE_READ(executable, f_path);
    path_length = bpf_d_path(&executable_path, key.path, sizeof(key.path));
    if (path_length < 0)
        return 0;

    runtime_ns = BPF_CORE_READ(task, se.sum_exec_runtime);
    accumulated = bpf_map_lookup_elem(&cpu_ns_by_executable, &key);
    if (accumulated)
        __sync_fetch_and_add(accumulated, runtime_ns);
    else
        bpf_map_update_elem(&cpu_ns_by_executable, &key, &runtime_ns, BPF_ANY);
    return 0;
}

char LICENSE[] SEC("license") = "GPL";
