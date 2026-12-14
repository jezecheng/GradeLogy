# LaTeX worker host seccomp policy

The worker image does not install or override seccomp. The `latex-worker`
services in `docker-compose.yml` and `docker-compose.branch.yml` therefore
inherit the Docker daemon's default seccomp profile. That profile may reject
Landlock on older Docker releases. The runtime intentionally fails closed if
Landlock cannot be enabled; do not work around this with
`seccomp=unconfined`.

Before enabling the worker, check the active daemon profile on the deployment
host. If it does not permit the calls below, use a custom profile derived from
that daemon's default profile and select it for the worker service with
`security_opt: ["no-new-privileges:true", "seccomp=/absolute/host/path/latex-worker-seccomp.json"]`.
Keep the default profile's ordinary runtime allowlist and argument filters;
make only the narrow additions below. Do not use this snippet as a complete
replacement seccomp profile.

## Required syscall allowances

- Landlock: `landlock_create_ruleset` (syscall 444), `landlock_add_rule`
  (445), and `landlock_restrict_self` (446). The worker uses ruleset-version
  query, path-beneath rules, and `restrict_self` with flags zero.
- `prctl`, constrained by arguments to the worker's uses only:
  - `PR_SET_NO_NEW_PRIVS` (option 38, value 1)
  - `PR_SET_SECCOMP` (option 22, `SECCOMP_MODE_FILTER` value 2)
  - `PR_CAP_AMBIENT` (option 47, `PR_CAP_AMBIENT_CLEAR_ALL` value 4)
- `capset` to clear the child effective, permitted, and inheritable sets
  (syscall 126 on x86-64; 91 on AArch64).
- `setgroups`, `setresgid`, `setresuid`, and `setegid` for the supervisor's
  configured compile identity and private workspace setup, plus `fchownat`
  for changing only the per-job tree's group ownership.

Retain the daemon profile's argument filtering for all other `prctl` calls.
The worker separately clears child capabilities, sets no-new-privileges, adds
Landlock restrictions, and installs its own network-denying seccomp filter
before executing TeX or `pdfinfo`.

## Required denials

The host profile must continue to deny `socket`, `socketpair`, `connect`,
`bind`, `listen`, `accept`, `accept4`, `sendto`, `recvfrom`, `sendmsg`,
`recvmsg`, `sendmmsg`, `recvmmsg`, `setsockopt`, `getsockopt`, `shutdown`,
and `io_uring_setup/register/enter`; mount syscalls (`mount`, `umount2`,
`pivot_root`, `open_tree`, `move_mount`, `fsopen`, `fsmount`, `fspick`,
`mount_setattr`); `unshare`; `setns`; and `ptrace`, `process_vm_readv`,
`process_vm_writev`, `kcmp`, and `pidfd_getfd`. Do not grant `CAP_SYS_ADMIN`,
`CAP_SYS_PTRACE`, `CAP_NET_ADMIN`, or `CAP_DAC_OVERRIDE`.

Both Compose services must retain `network_mode: none`, `cap_drop: [ALL]`,
only `SETUID`/`SETGID` in `cap_add`, `no-new-privileges:true`, and the existing
read-only package-cache mount. If the host cannot apply this policy, leave the
worker disabled: the runtime's Landlock setup must not be bypassed.

This policy has not been validated against a Linux Docker daemon in this
environment. Verify it on the target host before deployment.
