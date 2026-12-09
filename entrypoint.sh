#!/bin/sh
# Run the server as the owner of the repository folder, so that pushes create files that
# belong to whoever owns that folder on the host.
set -e

run=  # started with --user: keep that user
if [ "$(id -u)" = 0 ]; then
    uid=$(stat -c %u "$REPOCAPSULE_DIR")
    gid=$(stat -c %g "$REPOCAPSULE_DIR")

    # Never run as the host's root (container root is the host's unless user namespaces remap
    # it). A root-owned folder is usually Docker Desktop's, which any uid can write to, or one
    # Docker created, which uid 1000 can't: pushes then fail with an error saying how to fix it.
    read -r inside outside count < /proc/self/uid_map
    if [ "$uid" = 0 ] && [ "$inside $outside $count" = "0 0 4294967295" ]; then
        uid=1000 gid=1000
    fi

    # An arbitrary uid has no home directory in the image.
    export HOME=/
    run="setpriv --reuid=$uid --regid=$gid --clear-groups"
fi

exec $run "$@"
