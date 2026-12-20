set -eu
mkdir -m 700 /tmp/store /tmp/repo
bd=/opt/mcp-lab/components/beads/1.4.0/linux_amd64/bin/bd
run_bd() {
 mode=$1; shift
 if [ "$mode" = write ]; then set -- --bind /tmp/store /store -- "$@"; else set -- --overlay-src /tmp/store --tmp-overlay /store -- "$@"; fi
 unshare --user --map-current-user --net -- bwrap --unshare-user --unshare-ipc --unshare-pid --unshare-uts --unshare-cgroup-try --die-with-parent --new-session --cap-drop ALL --clearenv --proc /proc --dev /dev --size 67108864 --tmpfs /tmp --ro-bind "$bd" /bd --chdir /tmp --ro-bind /lib64/ld-linux-x86-64.so.2 /lib64/ld-linux-x86-64.so.2 --ro-bind /lib/x86_64-linux-gnu/libc.so.6 /libs/libc.so.6 --setenv BEADS_DIR /store --setenv HOME /tmp --setenv TMPDIR /tmp --setenv BD_DISABLE_METRICS 1 --setenv CI true --setenv BD_NON_INTERACTIVE 1 --setenv LD_LIBRARY_PATH /libs "$@"
}
run_bd write /bd --sandbox init --quiet --stealth --skip-agents --skip-hooks --non-interactive --init-if-missing --prefix lab
run_bd read /bd --sandbox ready --readonly --brief --limit 0 --json
echo beads_synthetic=PASS
git -C /tmp/repo init -q
git -C /tmp/repo -c user.name=Test -c user.email=test@example.invalid commit --allow-empty -qm base
bwrap --unshare-all --unshare-net --die-with-parent --new-session --cap-drop ALL --clearenv --proc /proc --dev /dev --tmpfs /tmp --ro-bind /usr /usr --symlink usr/lib /lib --symlink usr/lib64 /lib64 --ro-bind /tmp/repo /repo --chdir /repo -- /usr/bin/git status --porcelain
echo git_synthetic=PASS
spec=$(find /opt/mcp-lab/components/openspec -type f -name openspec | head -1)
[ -n "$spec" ] || { echo "OpenSpec executable missing" >&2; exit 1; }
if [ -n "$spec" ]; then
 mkdir -p /tmp/repo/openspec/changes /tmp/repo/openspec/specs
 bwrap --unshare-all --unshare-net --die-with-parent --new-session --cap-drop ALL --clearenv --proc /proc --dev /dev --tmpfs /tmp --ro-bind /usr /usr --symlink usr/lib /lib --symlink usr/lib64 /lib64 --ro-bind "$spec" /openspec --bind /tmp/repo /repo --chdir /repo --setenv HOME /tmp -- /openspec list --json
 echo openspec_synthetic=PASS
fi
