#!/usr/bin/env python3
"""Check exported facts and turn them into OpenVoxDB commands.

    catalog-diff/prepare-facts.py FACTS_DIR COMMANDS_DIR NODES_JSON

FACTS_DIR holds one CERTNAME.json per node, as export-facts.rb writes them. Only
"certname" and "values" are required. run.sh submits what ends up in COMMANDS_DIR,
and summary.py reads NODES_JSON to say which nodes the diff covers.
"""

import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path


def load(path):
    """Read one node's file, refusing anything that would give a misleading diff."""
    try:
        node = json.loads(path.read_text(encoding="utf-8"))
        certname, values = node["certname"], node["values"]
    except (KeyError, TypeError, ValueError) as error:
        sys.exit(f"{path}: not an exported node: {error!r}")

    # The name ends up in a URL and in a comma-separated list.
    if not re.fullmatch(r"[a-z0-9_][a-z0-9._-]*", str(certname)) or path.stem != certname:
        sys.exit(f"{path}: certname {certname!r} is not valid or does not match the file name")

    # Without it the server compiles the node with no certificate extensions, so a
    # node classified by pp_role silently gets the default role in both catalogs.
    trusted = values.get("trusted") if isinstance(values, dict) else None
    if not isinstance(trusted, dict) or not {"authenticated", "certname", "extensions"} <= trusted.keys():
        sys.exit(f"{path}: no usable 'trusted' fact. Export the facts from OpenVoxDB, not from Facter.")
    return node


def main():
    facts_dir, commands_dir, nodes_json = map(Path, sys.argv[1:])
    nodes = [load(path) for path in sorted(facts_dir.glob("*.json"))]
    if not nodes:
        sys.exit(f"No *.json files in {facts_dir}")

    commands_dir.mkdir(parents=True)
    now = datetime.now(timezone.utc).isoformat()
    for node in nodes:
        command = {
            "certname": node["certname"],
            "environment": "production",
            # The time of loading, not of collection: OpenVoxDB expires nodes whose
            # facts are older than its node-ttl.
            "producer_timestamp": now,
            "producer": "puppet",
            "values": node["values"],
        }
        (commands_dir / f"{node['certname']}.json").write_text(json.dumps(command), encoding="utf-8")

    summary = [{key: node.get(key) for key in ("certname", "collected", "group", "group_size")} for node in nodes]
    nodes_json.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print("\n".join(node["certname"] for node in nodes))


if __name__ == "__main__":
    main()
