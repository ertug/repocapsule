# Advanced usage

This page covers less common tasks, building on [Quick start](../README.md#quick-start) and [Usage](../README.md#usage) in the README.

- [Restoring an old capsule](#restoring-an-old-capsule)
- [Collaborating on a repo](#collaborating-on-a-repo)
- [Resolving a conflict](#resolving-a-conflict)
- [Reaching the server from remote machines](#reaching-the-server-from-remote-machines)
- [Reaching the server by another hostname](#reaching-the-server-by-another-hostname)
- [Building the image yourself](#building-the-image-yourself)
- [Running without a container](#running-without-a-container)

## Restoring an old capsule

The server accepts force pushes and deletions of branches and tags, and keeps no reflog. But each push deletes the old capsule, and your cloud storage usually keeps deleted files in its trash or version history for a while (often 30 days). From there you can restore a deleted repo, or the repo as it was before any push. Each capsule's name gives the time (UTC) of the push that wrote it.

**To bring back a deleted repo,** restore its capsule to its original folder and name, and let it sync.

**To undo a push entirely,** restore the capsule it replaced to its original folder and name, delete the current one, and let it sync. This also undoes any later pushes.

**To undo only part of a push** (say, to bring back a branch it deleted), restore the old capsule but keep the current one, then [resolve the conflict](#resolving-a-conflict) this creates, with the restored capsule as `a`. The result keeps everything from before the push, plus what the push added: new branches and tags, and new commits on existing branches. In the recipe, the second fetch rejects the branches the push rewrote: skip merging those to undo the rewrite.

Clones that pulled the bad push have it in their local branches too. Run `git fetch` there, then reset each recovered branch to `origin/<branch>`.

## Collaborating on a repo

Share a repo by sharing a folder that holds it, not its capsule: each push replaces the capsule with a new file, which a shared file wouldn't follow. Put in that folder only repos you share with the same people (e.g. push the repo as `/shared/my-app.git` and share `shared/`), and give the repo its own password, since collaborators need to know it.

You and your collaborators each first have git remember one password per repo, as in [Multiple passwords](../README.md#multiple-passwords). Otherwise git sends the password it remembers for other repos without asking: your first push would make it the shared repo's password, and later the shared password and each person's own would keep replacing each other.

To share a repo you already have, copy it to the new path with a new password, point your clones at it, and then delete the old repo's capsule:
```sh
git clone --mirror http://localhost:8248/my-app.git my-app-copy.git
git -C my-app-copy.git push --mirror http://localhost:8248/shared/my-app.git   # asks for the new password
rm -rf my-app-copy.git
git remote set-url origin http://localhost:8248/shared/my-app.git              # in each clone
rm ~/Dropbox/repocapsule/my-app.<time>.<user>.<id>.bundle.gpg                  # the old repo's capsule
```

If the repo already has a password of its own that you can share, [move its capsule](../README.md#renaming-deleting-and-backing-up-a-repo) into the shared folder instead.

Collaborators each put the shared folder in their own repocapsule folder, in the same place as yours, so the repo has the same URL path for everyone (e.g. `http://localhost:8248/shared/my-app.git`). In Dropbox, a folder shared with you appears at the top of your Dropbox, so move it from there into your repocapsule folder. They then clone the repo from their own server with the password you gave them and their own username (e.g. `bob-desktop`; see [Usernames](../README.md#usernames)), so every capsule shows who pushed it.

You can share repos with any number of groups, each with its own password:
```sh
git clone http://localhost:8248/my-app.git         # your own password
git clone http://localhost:8248/acme/app.git       # the password shared with Acme
git clone http://localhost:8248/globex/site.git    # the password shared with Globex
```

## Resolving a conflict

A conflict loses nothing: each push's commits are in its own capsule, and resolving it merges them into a single capsule.

![A conflict and its resolution: one capsule synced everywhere; alice-laptop and bob-desktop each push before syncing, leaving two capsules, so pulls and pushes are blocked; a new repo fetches both read-only, merges, and pushes to the URL listing both ids, leaving one capsule again](conflict.svg)

A repo in conflict can't be cloned or fetched (`409 Conflict`), and pushes to it are rejected. Either way git shows the repo's capsules (see [Conflicts](../README.md#conflicts) for how this happens), each with a URL it is served at read-only:
```
remote: ======================================================================
remote: error: my-app.git has more than one capsule
remote:
remote: Cloud storage may still be syncing a push, which clears by itself: try
remote: again shortly. If this lasts, it is a conflict: servers on different
remote: machines pushed to it before their storage synced. Each capsule is
remote: served read-only:
remote:   http://localhost:8248/my-app@1a2b3c4d.git  (my-app.20261030T101500Z.alice-laptop.1a2b3c4d.bundle.gpg)
remote:   http://localhost:8248/my-app@5e6f7a8b.git  (my-app.20261030T101502Z.bob-desktop.5e6f7a8b.bundle.gpg)
remote: See "Resolving a conflict":
remote: https://github.com/ertug/repocapsule/blob/main/docs/advanced-usage.md#resolving-a-conflict
remote: ======================================================================
```

To resolve it, create a new repo, fetch every capsule, merge what diverged, and push the result to the URL that lists the capsules by their ids (the part of their names just before `.bundle.gpg`), joined by `+`:
```sh
git init -b resolving my-app-resolve && cd my-app-resolve
git remote add a http://localhost:8248/my-app@1a2b3c4d.git
git remote add b http://localhost:8248/my-app@5e6f7a8b.git
git fetch a 'refs/*:refs/*'
git fetch b 'refs/*:refs/*'
# for each "! [rejected] <branch>" from the second fetch:
git switch <branch> && git merge b/<branch>
git push http://localhost:8248/my-app@1a2b3c4d+5e6f7a8b.git 'refs/heads/*' 'refs/tags/*' 'refs/notes/*'
```

- **The placeholder branch** (`resolving`) is there because git refuses to fetch into the branch that is checked out, even one without commits yet. It disappears with the first `git switch`.
- **The first fetch** creates every branch of `a` as a local branch, along with its tags.
- **The second fetch** fast-forwards those branches or adds the ones only `b` has, and rejects the ones that diverged, so it exits with an error (mind `set -e` in scripts). It also stores all of `b`'s branches as `b/*`, so the rejected ones can be merged. A branch is also rejected when `b` is merely behind; merging it then reports "Already up to date".
- **Tags** that differ between the capsules are rejected by the second fetch too ("would clobber existing tag"). To keep `b`'s version of a tag instead, run `git fetch b +refs/tags/<tag>:refs/tags/<tag>`.
- **The push** succeeds only if the password decrypts every capsule and the URL lists exactly the repo's capsules. If another capsule synced in after you fetched, the push is rejected and lists every capsule: resolve again, starting from all of them. The URL works only for this one push; afterwards, use the repo's own URL.

> [!WARNING]
> The push replaces every capsule at once, so whatever it leaves out is gone. Look over the result before pushing, e.g. with `git log --oneline --graph --all`.
>
> It sends only branches, tags, and notes. Refs in other namespaces (e.g. `refs/replace/*`) are fetched too, but are pushed only if you add a refspec for them.

Existing clones of the repo pick up the result with an ordinary `git pull`.

## Reaching the server from remote machines

To use another machine's server, for example from a machine without a cloud folder, reach it only over an encrypted connection, since the server speaks plain HTTP.

**On a VPN** that encrypts traffic itself, such as Tailscale or WireGuard, also publish the port on the host's VPN address: add e.g. `-p 100.64.0.1:8248:8248` to the [quick start](../README.md#quick-start)'s command. Then use that address, or a [hostname](#reaching-the-server-by-another-hostname) for it. Anyone who can reach that address can open the [overview page](../README.md#viewing-an-overview-of-your-repos), which needs no password and shows your repos' names and who pushed them.

**Without such a VPN,** use an SSH tunnel.

## Reaching the server by another hostname

The server answers only requests addressed to a hostname without a dot (`localhost`, a container's name), a hostname under one of `.localhost`, `.internal`, `.local`, `.home.arpa`, `.lan`, or an IP address. It rejects any other with `403 Forbidden`. This protects against [DNS rebinding](https://en.wikipedia.org/wiki/DNS_rebinding), where a malicious web page points its own domain at `127.0.0.1` to read the server's responses.

To use any other hostname, list it in `REPOCAPSULE_HOSTS` (separate several hostnames with commas): remove the container (`docker rm -f repocapsule`) and start it again with e.g. `-e REPOCAPSULE_HOSTS=mybox.home` added to the [quick start](../README.md#quick-start)'s `docker run` command. This changes only which hostnames the server answers to, not where it listens: to reach it from other machines, see [Reaching the server from remote machines](#reaching-the-server-from-remote-machines).

## Building the image yourself

To build the image instead of using the prebuilt one (see the [Dockerfile](../Dockerfile)), run:
```sh
docker build --pull -t repocapsule https://github.com/ertug/repocapsule.git
```

Then use `repocapsule` in place of `ghcr.io/ertug/repocapsule` in the `docker run` command. To [update](../README.md#updating), run the build again instead of `docker pull`, then remove the container and start it again as usual.

## Running without a container

On Linux or macOS, you can also run the server from a checkout of this repo with [uv](https://docs.astral.sh/uv/getting-started/installation/). It needs `git` and `gpg` installed, e.g. with `sudo apt install git gpg gpg-agent` on Debian or Ubuntu, or `brew install git gnupg` on macOS:
```sh
git clone https://github.com/ertug/repocapsule.git
cd repocapsule
uv run serve.py ~/Dropbox/repocapsule
```

It listens on `127.0.0.1:8248`, which you can change with e.g. `--bind 127.0.0.1:9000` at the end. It keeps running in that terminal until you stop it with Ctrl+C.
