# repocapsule

[![Tests](https://github.com/ertug/repocapsule/actions/workflows/tests.yml/badge.svg)](https://github.com/ertug/repocapsule/actions/workflows/tests.yml)
[![Version](https://img.shields.io/github/v/tag/ertug/repocapsule?sort=semver)](https://github.com/ertug/repocapsule/tags)
[![License: GPL v3](https://img.shields.io/github/license/ertug/repocapsule)](LICENSE)

Keeps your **private Git repositories** safely synced through the **cloud storage** you already use: Dropbox, Google Drive, iCloud Drive, OneDrive, or any other.

repocapsule is a **local Git server** that lets you (or your agents) push and pull as usual over HTTP. Under the hood, it stores each repo in your cloud folder as a *capsule*: a **single encrypted file**.

Use it for personal projects, notes, dotfiles, and sensitive documents: any number of small to medium repos, each yours alone or shared with a few collaborators, on one machine or several.

![Animated demo: git push on a laptop has its repocapsule server encrypt the repo into a new capsule in the cloud folder, replacing the old one; cloud storage syncs that one file to a desktop, where git pull has the server there decrypt the capsule](docs/demo.svg)

## Why repocapsule?

- **Safe to sync.** Git's many small files and lock files [can get corrupted](https://karamatli.com/posts/git-repository-in-dropbox-corruption/) in cloud storage. Here each repo is a single immutable file, which syncs reliably. Git's maintainer [suggests the same](#capsule-files) for syncing a repo. See [How it works](#how-it-works).
- **End-to-end encrypted.** Your repos stay private wherever their capsules go, and can't be altered undetected. See [Encryption and integrity](#encryption-and-integrity).
- **Offline-first.** All your repos are always with you. The server runs on your own machine, so clone, pull, and push need no connection. Nothing to remember once you're back online: your cloud storage uploads your pushes and syncs them to any other machines.
- **Standard Git clients.** It speaks Git's native HTTP protocol, so all Git clients just work with nothing to install: the CLI, desktop apps, editors, and more.
- **Agent-friendly.** Let coding agents give each of your projects a repo with a single `git push`. Sandboxed agents need nothing installed, only a URL and a password. They can reach [only the repos you choose](#agents-and-collaborators), and nothing else in your cloud storage.
- **No lock-in.** Each capsule is a standard OpenPGP file wrapping a Git bundle, so `gpg` and `git` alone can [get your data back](#recovering-a-repo-without-the-server).

### Compared to alternatives

| | repocapsule | Git host (e.g. GitHub) | Repo in a cloud folder | [git-remote-dropbox](https://github.com/anishathalye/git-remote-dropbox) | [git-remote-gcrypt](https://github.com/spwhitton/git-remote-gcrypt)\* |
|---|:---:|:---:|:---:|:---:|:---:|
| **No corruption or lost pushes** | ✅ | ✅ | ❌ | ✅ | ❌ |
| **End-to-end encrypted** | ✅ | ❌ | ❌ | ❌ | ✅ |
| **Offline-first** | ✅ | ❌ | ✅ | ❌ | ✅ |
| **Standard Git clients** | ✅ | ✅ | ✅ | ❌ | ❌ |
| **No server to run** | ❌ | ✅ | ✅ | ✅ | ✅ |
| **Suits large repos** | ❌ | ✅ | ✅ | ❌ | ✅ |

<sub>\* git-remote-gcrypt with its `local` backend pointing to a cloud folder.</sub>

### More features

- **Easy to move in and out.** Push an existing repo to repocapsule to start using it. If a repo grows large or should go public, push it to GitHub or another Git host.
- **Collaborative.** Share a repo with others by [sharing its folder](docs/advanced-usage.md#collaborating-on-a-repo) in your cloud storage. Each collaborator runs a local server.
- **Secure.** It runs on your machine, isolated in a container by default, not on the internet. Access to each repo is password-protected. The server answers only to local hostnames, which blocks [DNS rebinding](docs/advanced-usage.md#reaching-the-server-by-another-hostname) attacks. Capsules never contain hooks or config, so a repo can't make the server run code of its own.
- **Self-checking.** Each capsule's name carries its [checksum](#encryption-and-integrity), so the server detects damage such as bit rot, even in repos you aren't using. Every push also verifies its new capsule before deleting the old one.
- **At a glance.** An [overview page](#viewing-an-overview-of-your-repos) lists every repo with its clone URL and its capsules: their size, push time, who pushed them, and whether their checksums match. It also flags any repo in [conflict](#conflicts).
- **Simple design.** It reinvents neither Git nor encryption: a small Python app manages the capsules, handing each request to Git's own HTTP backend and all encryption to GnuPG. The server stores no passwords, since each repo's password both authenticates clients and encrypts its capsule. See [How it works](#how-it-works).

## Quick start

The **recommended way** is to run the server using the prebuilt image on [Docker](https://docs.docker.com/get-started/get-docker/).

Alternatively, you can
- use [Podman](https://podman.io/) or [container](https://github.com/apple/container) (Apple) in place of `docker`,
- [build the image yourself](docs/advanced-usage.md#building-the-image-yourself),
- or [run it without a container](docs/advanced-usage.md#running-without-a-container).

### 1. Start the server

Create a folder for your repos in your cloud storage. Replace `~/Dropbox` below with your cloud folder (tip: drag the folder into your terminal to paste its path).
```sh
mkdir ~/Dropbox/repocapsule
docker run -d -p 127.0.0.1:8248:8248 \
  --volume ~/Dropbox/repocapsule:/srv/repocapsule \
  --restart unless-stopped \
  --name repocapsule \
  ghcr.io/ertug/repocapsule
```

Open the overview page at <http://localhost:8248/>: it says *No repositories yet*.

> [!IMPORTANT]
> On macOS and Windows, make sure that the repocapsule folder is not online-only: choose **Make available offline** in Dropbox or Google Drive, **Always keep on this device** in OneDrive, or **Keep Downloaded** in iCloud Drive.

### 2. Create a repo

The first push creates the repo and sets its [password](#passwords). The password is used to encrypt the repo, so it must be at least 24 characters. Generate one (e.g. `openssl rand -hex 32`) and keep a copy somewhere safe. Choose a [username](#usernames) that contains this machine's name (e.g. `alice-laptop`).
```sh
cd my-project             # any Git repo
git remote add origin http://localhost:8248/my-project.git
git push -u origin main   # asks for a username and password
```

The [overview page](#viewing-an-overview-of-your-repos) now lists the new repo.

Once you've put a copy of the password somewhere safe, check it by pasting it from there:
```sh
git -c credential.helper= pull    # ignores any saved password, so Git asks again
```
It should print `Already up to date.` If Git rejects it, see [Fixing a mistyped password](#fixing-a-mistyped-password).

> [!WARNING]
> If you lose a repo's password, you lose that repo. There is no way to reset or recover a lost password.

### 3. Clone it anywhere

Your cloud storage now holds the repo as one capsule and syncs it to any other machines. To clone it on any machine running the server:
```sh
git clone http://localhost:8248/my-project.git
```

You (or your agents) can also clone and push from a [container or VM](#reaching-the-server) on any of those machines.

## Usage

### Usernames

repocapsule has no users: only the repo's password is checked.

Git asks for a username too. The server doesn't check it, but each push includes it in the capsule's name (see [How it works](#how-it-works)). Choose a username that contains the machine's name (e.g. `alice-laptop`). It comes in handy later: the [overview](#viewing-an-overview-of-your-repos) page and [conflicts](#conflicts) show who pushed each capsule, and from which machine.

### Passwords

The first push to a repo sets its password, which must be at least 24 characters. Generate one (e.g. `openssl rand -hex 32`) and paste it rather than typing it. The password is used to encrypt the repo, so keep a copy somewhere safe. If you lose a repo's password, you lose that repo.

#### Remembering passwords
On macOS and Windows, Git remembers the username and password after the first prompt. On Linux, set up a [credential helper](https://git-scm.com/docs/gitcredentials), for example `store`, which keeps them unencrypted in `~/.git-credentials`:
```sh
git config --global credential.helper store
```
Git remembers one password per host and username. The simplest setup is therefore one password for all your repos, which Git asks for once.

#### Multiple passwords
You can give some repos a password of their own, such as those an [agent or collaborator](#agents-and-collaborators) works on. For these, have Git remember one password per repo. Also set your username once, so Git doesn't ask for it with each repo. Git then asks for each repo's password once. Replace `alice-laptop` with your username, and `localhost:8248` if your server uses another address:
```sh
git config --global credential.http://localhost:8248.useHttpPath true
git config --global credential.http://localhost:8248.username alice-laptop
```

You can also put the password in the URL, but then it ends up in the repo's `.git/config` and in your shell history:
```
http://alice-laptop:<password>@localhost:8248/my-project.git
```

#### Fixing a mistyped password
Nothing asks you to confirm the password, so a mistyped one becomes the repo's password. Git may also [remember it](#remembering-passwords), so the mistake shows only once you need the password again. Check your copy right after the first push, as shown in the [quick start](#2-create-a-repo). If Git rejects it, start over while your local repo still has everything. [Delete the repo's capsule](#renaming-deleting-and-backing-up-a-repo) from your repocapsule folder, then make Git forget any password it saved and push again:
```sh
printf 'url=http://localhost:8248/my-project.git\n' | git credential reject
git push -u origin main
```

### Viewing an overview of your repos

Open the server's root URL (e.g. <http://localhost:8248/>) in a browser for a page listing every repo with its clone URL and its capsules. For each capsule, it shows its size, push time, the username that pushed it, and whether its checksum still matches. It doesn't decrypt them, so it needs no password.

- **A checksum mismatch** means cloud storage is still syncing the capsule (clears by itself), or the capsule is [damaged](#encryption-and-integrity).
- **Two capsules** mean a push that cloud storage is still syncing (clears by itself), or a [conflict](#conflicts).

<table>
  <tr>
    <td width="50%" valign="top"><img src="docs/overview-healthy.png" alt="Overview page listing repos, all healthy"></td>
    <td width="50%" valign="top"><img src="docs/overview-unhealthy.png" alt="Overview page listing repos, some unhealthy"></td>
  </tr>
  <tr>
    <td align="center"><em><strong>Healthy:</strong> one intact capsule per repo</em></td>
    <td align="center"><em><strong>Unhealthy:</strong> a repo in conflict and two checksum mismatches</em></td>
  </tr>
</table>

### Reaching the server

**From the machine itself,** use `http://localhost:8248/my-project.git`.

**From a container,** such as a sandboxed coding agent, use `host.docker.internal:8248` on Docker Desktop (macOS, Windows). Otherwise, put the containers on a [user-defined network](https://docs.docker.com/engine/network/drivers/bridge/) and use `repocapsule:8248`.

**From a virtual machine,** use `host.lima.internal:8248` in Lima, or `10.0.2.2:8248` with QEMU's user networking or VirtualBox's NAT. On a bridged or host-only network (libvirt, Multipass, Hyper-V, UTM, Parallels), the VM can't reach the host's `127.0.0.1`. Publish the port on the host's address on that network as well, and use that address. For libvirt's default network, add `-p 192.168.122.1:8248:8248` to the `docker run` command from the [quick start](#quick-start). For [kvm-sandbox](https://github.com/ertug/kvm-sandbox), add `-p 10.248.0.254:8248:8248` and allow the port in its [private address allowlist](https://karamatli.com/posts/network-isolated-kvm-sandbox-ai-agents/#private-address-allowlist).

![Local Git clients reach the server at localhost:8248, containers at host.docker.internal:8248, and VMs at host.lima.internal:8248](docs/reaching.svg)

### Agents and collaborators

**Agents** sandboxed in a container or VM use your server at an address from [Reaching the server](#reaching-the-server), and never see your cloud folder. To limit an agent to some repos, give those repos [a new password](#multiple-passwords), and give the agent only that password: it can then clone and push them, and none of your others. Give agents a username of their own, such as `alice-laptop-agent`, so the [overview](#viewing-an-overview-of-your-repos) shows which pushes came from them.

**Collaborators** are other people, each running a server for a folder shared from your cloud storage. Those servers decrypt the capsules, so collaborators need each shared repo's password: use a new one. See [Collaborating on a repo](docs/advanced-usage.md#collaborating-on-a-repo).

### Renaming, deleting, and backing up a repo

Repo paths can be nested (`/work/my-app.git`, `/personal/dotfiles.git`), and capsules go in matching subfolders of your repocapsule folder. The server keeps no record of repos beyond their capsules, so you can rename, delete, and back up a repo by working on its capsule file.

**To rename or move a repo,** rename or move its capsule, changing only the repo path at the start of its name, then point clones at the new URL. For example, to turn `/my-app.git` into `/work/app.git`:
```sh
cd ~/Dropbox/repocapsule
mkdir work
mv my-app.20261030T101500Z.alice-laptop.1a2b3c4d.bundle.gpg \
   work/app.20261030T101500Z.alice-laptop.1a2b3c4d.bundle.gpg
git remote set-url origin http://localhost:8248/work/app.git   # in each clone
```

**To delete a repo,** delete its capsule. A push that leaves no branches or tags also deletes the repo. Either way, your cloud storage may keep a copy in its trash or version history, which lets you [undo the deletion](docs/advanced-usage.md#restoring-an-old-capsule).

**To back up a repo,** copy its capsule somewhere outside your repocapsule folder. Back up the password too, separately, since the copy is useless without it. To restore, [copy the capsule back into place](docs/advanced-usage.md#restoring-an-old-capsule), or [recover the repo without the server](#recovering-a-repo-without-the-server). Alternatively, use `git clone --mirror` to obtain an unencrypted bare repo holding all branches and tags.

### Updating

Pull the new image, remove the container, and start it again with the `docker run` command from the [quick start](#quick-start):
```sh
docker pull ghcr.io/ertug/repocapsule
docker rm -f repocapsule
```

## Advanced usage

Less common tasks have [a page of their own](docs/advanced-usage.md):

- [Restoring an old capsule](docs/advanced-usage.md#restoring-an-old-capsule): bring back a deleted repo, or the repo as it was before a push, from your cloud storage's trash or version history.
- [Collaborating on a repo](docs/advanced-usage.md#collaborating-on-a-repo): share a repo with others through a shared folder in your cloud storage.
- [Resolving a conflict](docs/advanced-usage.md#resolving-a-conflict): merge the capsules left by pushes from different machines before their storage synced. This is rare, and nothing is lost.
- [Reaching the server from remote machines](docs/advanced-usage.md#reaching-the-server-from-remote-machines): use another machine's server over a VPN or SSH tunnel, for example from a machine without a cloud folder.
- [Reaching the server by another hostname](docs/advanced-usage.md#reaching-the-server-by-another-hostname): let the server answer requests addressed to a hostname of your own, such as `mybox.home`.
- [Building the image yourself](docs/advanced-usage.md#building-the-image-yourself): build the container image from source instead of using the prebuilt one.
- [Running without a container](docs/advanced-usage.md#running-without-a-container): run the server from a checkout with uv.

## Performance and tips

Every push rewrites the whole repo as a new capsule, which your sync app uploads and each of your other machines downloads. The old capsule is usually kept in your cloud storage's trash or version history for a while, which some providers count toward your quota.

The server responds instantly for small repos and stays reasonably fast for medium ones. How long a request takes depends on the repo's total size, how many Git objects it holds, and the machine running the server. Most of that time goes to unpacking a capsule, so pushes take longest, as does the first request after a capsule syncs in from another machine. Later requests reuse the copy already unpacked in the cache.

To sync less data and keep requests fast:

- **Start a fresh repo when history piles up.** Push the current files as a new repo, and keep the old one as an archive, for example by [moving its capsule](#renaming-deleting-and-backing-up-a-repo) under `archive/`.
- **Give large files that rarely change a repo of their own,** such as images, binaries, or datasets. A small change elsewhere then doesn't rewrite them. To link the two, add it as a [submodule](https://git-scm.com/book/en/v2/Git-Tools-Submodules) with a relative URL: `git submodule add ../my-app-assets.git assets`.
- **Keep large files that don't need encryption beside the capsules,** in your repocapsule folder. The server has no Git LFS support, but it doesn't touch any extra files or folders you put there.

## How it works

The server is a small Python WSGI app, served by gunicorn in a container. It passes each Git request to `git http-backend` and leaves all encryption to `gpg`. It also serves the [overview of your repos](#viewing-an-overview-of-your-repos) at `/`, the only page that needs no password. The server answers only to local hostnames, so a malicious web page can't read the overview through [DNS rebinding](docs/advanced-usage.md#reaching-the-server-by-another-hostname).

![Git clients talk HTTP to the repocapsule server, which stores each repo as one encrypted file in a cloud folder](docs/diagram.svg)

### Capsule files

Git's many small files and lock files can get corrupted in cloud storage: sync apps copy them separately and can deliver them out of order, leaving refs pointing to missing objects, bringing back deleted lock files, and dropping commits off branches (see [Why Git repositories in Dropbox get corrupted](https://karamatli.com/posts/git-repository-in-dropbox-corruption/)). A single file that is only ever replaced, never modified, syncs reliably. **Git's maintainer (Junio Hamano)** suggests the same [on Git's mailing list](https://lore.kernel.org/git/xmqqczdvaegs.fsf@gitster.g/) for syncing a repo through Dropbox: a bundle instead of the repo itself.

Repos live in your cloud folder, each as a single *capsule*: a [Git bundle](https://git-scm.com/docs/git-bundle) encrypted with OpenPGP, named after a fixed pattern. For example, `/work/my-app.git` is stored like `work/my-app.20261030T101500Z.alice-laptop.1a2b3c4d.bundle.gpg`. The name records the time (UTC) of the push that wrote the capsule, the username that push authenticated with (`alice-laptop`), and the capsule's id (the first 8 hex digits of its SHA-256 checksum):

![The capsule name work/my-app.20261030T101500Z.alice-laptop.1a2b3c4d.bundle.gpg split into its parts: repo path, push time (UTC), username, id, and file format](docs/capsule-name.svg)

### Request handling

Each request checks the capsule against the [checksum](#encryption-and-integrity) in its name. It then decrypts the capsule, which checks the password and the capsule's integrity. Clones, fetches, and pushes work from an unpacked copy. Each capsule is unpacked once and cached in the container's temporary directory, which is never synced. Requests to a repo run one at a time, while requests to different repos run in parallel.

Each push that makes a change:
1. writes a new capsule and flushes it to disk,
2. unpacks it to check that it decrypts and holds every pushed ref, which also leaves its cached copy ready for the next request,
3. moves it into place atomically,
4. and only then deletes the old one.

A failed write or check fails the push and keeps the old capsule. A concurrent clone never sees a partial capsule, and a crash never leaves one.

A capsule doesn't record which branch `HEAD` points to, so clones check out `main` if it exists, otherwise `master`, otherwise `trunk`, otherwise the first branch by name.

### Encryption and integrity

Capsules are always encrypted with standard OpenPGP using `gpg --symmetric` (AES-256, integrity-protected), so only someone with the password can read them, wherever copies end up: your cloud storage, its version history, every device it syncs to, backups, or a shared folder. Any change to a capsule's contents is detected, since it then fails to decrypt and the request fails with a 503. Repo names and folder structure, capsule sizes, push times, and the usernames that pushed remain visible.

![A capsule's layers: the capsule file wraps OpenPGP encryption, which wraps a Git bundle; checking the checksum needs no password, decrypting does](docs/capsule-layers.svg)

A capsule's [id](#capsule-files) is the first 8 hex digits of its SHA-256 checksum, so [bit rot](https://en.wikipedia.org/wiki/Data_degradation) can be detected without the password. The server checks this:

- on every request, failing the request with a 503 on a mismatch;
- at startup, logging every capsule that doesn't match (see `docker logs repocapsule`), so damage to an unused repo is reported too;
- each time the [overview](#viewing-an-overview-of-your-repos) loads.

A capsule still syncing in also fails this check until it has fully arrived. On macOS and Windows, so does a capsule the sync app lists but hasn't downloaded yet. If the mismatch lasts, make sure you are keeping the folder on this device, not online-only. If you are, the capsule is damaged: restore it from [a backup](#renaming-deleting-and-backing-up-a-repo) or from [your cloud storage's version history](docs/advanced-usage.md#restoring-an-old-capsule).

A repo's password is its encryption passphrase. Anyone holding a copy of the capsules can try to guess it offline at full speed. That's why it must be long: use a randomly generated one. `gpg`'s key stretching is set low: it costs time on every request and doesn't save a weak passphrase anyway.

Capsules use no public-key cryptography (no RSA or elliptic curves, no key exchange or signatures), so the move to post-quantum cryptography doesn't apply to them. A quantum computer would only speed up a brute-force search, halving its bits of security: AES-256 keeps about 128 bits, and so does a password from `openssl rand -hex 32` (256 random bits).

#### Recovering a repo without the server

Decrypt the capsule with the repo's password, then clone the bundle:

```sh
gpg -o my-app.bundle -d my-app.20261030T101500Z.alice-laptop.1a2b3c4d.bundle.gpg
git clone -b main my-app.bundle   # or whichever branch you have
```

### Conflicts

A conflict is unlikely in most use cases. It happens only when different machines push to the same repo before cloud storage has synced either push. That is more likely if you work offline on several machines, or with collaborators. Even if one happens, no data is lost.

![A conflict and its resolution: one capsule synced everywhere; alice-laptop and bob-desktop each push before syncing, leaving two capsules, so pulls and pushes are blocked; a new repo fetches both read-only, merges, and pushes to the URL listing both ids, leaving one capsule again](docs/conflict.svg)

Pushes are serialized only within a single server; nothing coordinates servers on different machines syncing the same folder. If two servers push to the same repo before either push has synced, both build on the same old capsule. Each writes its own new capsule and deletes the old one, so once synced, the repo has two capsules. Both pushes reported success.

repocapsule detects the conflict rather than resolving it. Cloning or fetching the repo then fails with `409 Conflict`, and pushing to it is rejected. Either way, Git shows the clashing capsules.

While cloud storage is still syncing a push, a server may also briefly see two capsules and report a conflict, or none and report the repo as not found (404). Retrying clears either.

Each capsule is also served read-only at a URL named after its id (`my-app@1a2b3c4d.git`), so both sides of a conflict can be fetched and merged. Pushing the result to the URL that lists every id (`my-app@1a2b3c4d+5e6f7a8b.git`) replaces all the capsules with one; see [Resolving a conflict](docs/advanced-usage.md#resolving-a-conflict).

## Contributing

See [CONTRIBUTING.md](.github/CONTRIBUTING.md) for running the tests and the linter.

## License

repocapsule keeps your private Git repositories safely synced through your cloud storage.\
Copyright (C) 2026 Ertuğ Karamatlı

This program is free software: you can redistribute it and/or modify it under the terms of the GNU General Public License as published by the Free Software Foundation, version 3 of the License.

This program is distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the GNU General Public License for more details.

You should have received a copy of the [GNU General Public License](LICENSE) along with this program. If not, see <https://www.gnu.org/licenses/>.
