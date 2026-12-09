"""repocapsule keeps your private git repositories safely synced through your cloud storage."""

# Bumped for each release, tagged v<version>: the minor number for a change users must act
# on, such as a new capsule format, the patch number otherwise.
__version__ = "0.1.0"

# The project's home, whose README the overview page and the server's messages link to.
PROJECT_URL = "https://github.com/ertug/repocapsule"

# The docs' "Resolving a conflict" section, which conflict messages link to.
CONFLICT_URL = PROJECT_URL + "/blob/main/docs/advanced-usage.md#resolving-a-conflict"

# The docs' "Reaching the server by another hostname" section, which rebound messages link to.
HOSTS_URL = (
    PROJECT_URL + "/blob/main/docs/advanced-usage.md#reaching-the-server-by-another-hostname"
)
