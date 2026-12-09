"""The server's defense against DNS rebinding: it answers only requests whose Host header names
it, as local hostnames and REPOCAPSULE_HOSTS do.
"""

import ipaddress

from repocapsule import HOSTS_URL

# Names under these aren't in public DNS, so a web page can't point one at this server's
# address (e.g. host.docker.internal, or a machine's mDNS name like mybox.local). All but .lan
# are reserved; .lan is only unassigned, but home routers use it so widely that it's unlikely
# ever to be assigned.
PRIVATE_SUFFIXES = (".localhost", ".internal", ".local", ".home.arpa", ".lan")
REBOUND_SUMMARY = "this server doesn't answer to the hostname {host!r}"
REBOUND_DETAIL = """\
This protects against DNS rebinding. To fix it, either
  - use localhost or the server's IP address in the URL instead, or
  - restart the server with that hostname in REPOCAPSULE_HOSTS:
      docker run -e REPOCAPSULE_HOSTS=<hostname> ...
See: """ + HOSTS_URL


def hostname(host):
    """Return `host` (a Host header's value) without its port or the dot that ends a fully
    qualified name, in lower case."""
    host = host.strip().lower()
    if host.startswith("["):
        return host[1:].partition("]")[0]
    return host.partition(":")[0].removesuffix(".")


def _is_ip(host):
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


def is_rebound(host, allowed):
    """Whether hostname `host` could be a domain that a web page pointed at this server's
    address (DNS rebinding) to read our responses. A name without a dot can't be registered,
    an IP address can't be rebound, and no browser leaves the header out."""
    return ("." in host and host not in allowed
            and not host.endswith(PRIVATE_SUFFIXES) and not _is_ip(host))
