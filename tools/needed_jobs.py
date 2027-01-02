"""The jobs of the generated build workflow that the given one needs, directly or not."""
import sys

import yaml

jobs = yaml.safe_load(open(".github/workflows/build.yaml", encoding="utf-8"))["jobs"]
needed = [sys.argv[1]]
for job in needed:  # grows while it is read
    needed += [n for n in jobs[job].get("needs", []) if n not in needed]
print(",".join(needed))
