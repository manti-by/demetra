#!/bin/sh
set -e

export HOME=/home/demetra

# The image stages the OpenCode agent definitions and skills in /opt because
# /home/demetra is a persistent volume that shadows anything baked into it.
# Copy them into the config on every start so the volume never serves a stale
# revision. Every replica shares that volume, so the copies are serialized
# through a lock file: the kernel drops the lock when a container dies, and the
# file is opened read-only so it does not matter which user created it.
copy_opencode_assets() {
    for kind in agents skills; do
        source_dir=/opt/demetra/opencode/$kind
        target_dir=/home/demetra/.config/opencode/$kind
        [ -d "$source_dir" ] || continue
        mkdir -p "$target_dir"
        cp -a "$source_dir"/. "$target_dir"/
        if [ "$(id -u)" = "0" ]; then
            chown -R demetra:demetra "$target_dir"
        fi
    done
}

opencode_config_dir=/home/demetra/.config/opencode
lock_file=$opencode_config_dir/.entrypoint.lock
mkdir -p "$opencode_config_dir"
if [ ! -e "$lock_file" ]; then
    # Create the lock in a subshell: a redirection failure there cannot end
    # this shell. An existing lock is only ever opened read-only below.
    ( : > "$lock_file" ) 2>/dev/null || true
fi
if command -v flock >/dev/null 2>&1 && [ -r "$lock_file" ]; then
    (
        flock -w 60 9 || true
        copy_opencode_assets
    ) 9<"$lock_file"
else
    copy_opencode_assets
fi

providers_config=/home/demetra/.config/opencode/providers.json
opencode_config=/home/demetra/.config/opencode/opencode.json
if [ -f "$providers_config" ]; then
    python /usr/local/bin/derive-opencode-config.py "$providers_config" "$opencode_config"
    if [ "$(id -u)" = "0" ]; then
        chown demetra:demetra "$opencode_config"
    fi
fi

if [ "$(id -u)" = "0" ]; then
    if [ ! -e /home/demetra/.home-ready ]; then
        chown demetra:demetra /home/demetra
        find /home/demetra -mindepth 1 \
            \( -path /home/demetra/.config/gh/hosts.yml \
               -o -path /home/demetra/.config/opencode/opencode.json \
               -o -path /home/demetra/.config/opencode/providers.json \
               -o -path /home/demetra/.local/share/opencode/auth.json \
               -o -name .ssh -o -name .gnupg -o -name .gitconfig -o -name .git-credentials \) -prune \
            -o -exec chown -h demetra:demetra {} +
        touch /home/demetra/.home-ready
        chown demetra:demetra /home/demetra/.home-ready
    fi

    mkdir -p /home/demetra/.config/gh /home/demetra/.local/share/opencode
    chown demetra:demetra /home/demetra/.config/gh /home/demetra/.local/share/opencode

    exec setpriv --reuid=demetra --regid=demetra --init-groups "$@"
fi

exec "$@"
