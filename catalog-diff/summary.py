#!/usr/bin/env python3
"""Summarize a Catalog Diff JSON report.

    catalog-diff/summary.py REPORT.json          # Markdown, for a pull request comment
    catalog-diff/summary.py --text REPORT.json   # plain text, for a terminal

Nodes that change in the same way are reported together. When run.sh used exported
facts, the nodes.json it leaves beside the report says what each node stands for and
how old its facts are.

Exits 1 when the report is missing, or any node failed to compile or is missing from it.
"""

import json
import sys
from datetime import datetime, timezone
from pathlib import Path


def node_reports(report):
    """Per-node entries sit beside the totals at the top level of the report."""
    return {
        name: data
        for name, data in sorted(report.items())
        if isinstance(data, dict) and "node_percentage" in data
    }


def unified_body(diff):
    """Drop the temp file names Catalog Diff puts in the unified diff header."""
    lines = diff.splitlines()
    return "\n".join(line for line in lines if not line.startswith(("--- ", "+++ ")))


def changes(data):
    """What changes on a node: added and removed resources, and a diff per changed one."""
    content = data.get("content_differences", {})
    diffs = []
    for resource, lines in data.get("differences_as_diff", {}).items():
        if resource in content:
            body = unified_body(content[resource])
        else:
            body = "\n".join(line.rstrip() for line in lines)
        diffs.append((resource, body))
    return (tuple(data["only_in_new"]), tuple(data["only_in_old"]), tuple(diffs))


def grouped(nodes):
    """Changed nodes grouped by identical changes, in node order."""
    groups = {}
    for name, data in nodes.items():
        if data["node_differences"]:
            groups.setdefault(changes(data), []).append(name)
    return [(names, change) for change, names in groups.items()]


def headline(nodes, failed):
    changed = sum(1 for data in nodes.values() if data["node_differences"])
    lines = [f"{changed} of {len(nodes) + len(failed)} nodes would change."]
    if failed:
        lines.append(f"{len(failed)} failed to compile.")
    return lines


def exported_nodes(report_path):
    """What run.sh recorded about exported facts, by certname. Empty for stand-in agents."""
    path = Path(report_path).with_name("nodes.json")
    if not path.exists():
        return {}
    return {node["certname"]: node for node in json.loads(path.read_text(encoding="utf-8"))}


def stands_for(node):
    """The kind of node an exported one represents, such as "webserver, AlmaLinux, 9 (214 nodes)"."""
    if not node.get("group"):
        return "itself"
    kind = ", ".join(str(value) for value in node["group"].values() if value is not None) or "no role"
    size = node.get("group_size") or 1
    return f"{kind} ({size} node{'' if size == 1 else 's'})"


def coverage(exported):
    """When the facts were collected, and what each exported node stands for."""
    collected = sorted(node["collected"] for node in exported.values() if node.get("collected"))
    if len(collected) == len(exported):
        oldest = datetime.fromisoformat(collected[0].replace("Z", "+00:00"))
        days = (datetime.now(timezone.utc) - oldest).days
        age = f"The oldest were collected on {oldest:%Y-%m-%d}, {days} day{'' if days == 1 else 's'} ago."
    else:
        age = "Some have no collection date."
    return (
        f"Compiled with facts exported from {len(exported)} node{'' if len(exported) == 1 else 's'}. {age} "
        "Kinds of node that are not listed were not compared.",
        [(name, stands_for(node)) for name, node in sorted(exported.items())],
    )


def markdown(nodes, failed, exported):
    out = ["## Catalog diff", ""]
    out += [f"**{line}**" for line in headline(nodes, failed)]
    out.append("")

    if exported:
        note, kinds = coverage(exported)
        out += [note, "", "| Node | Stands for |", "|---|---|"]
        out += [f"| `{name}` | {kind} |" for name, kind in kinds]
        out.append("")

    if nodes:
        out += ["| Node | Catalog changed | Added / removed | Differences |", "|---|---|---|---|"]
        for name, data in nodes.items():
            out.append(
                f"| `{name}` | {data['node_percentage']:.1f}% "
                f"| {data['added_and_removed_resources']} | {data['node_differences']} |"
            )
        out.append("")

    for name, error in sorted(failed.items()):
        out += [f"`{name}` failed to compile:", "", "```text", str(error).strip(), "```", ""]

    for names, (added, removed, diffs) in grouped(nodes):
        title = ", ".join(f"<code>{name}</code>" for name in names)
        out += [f"<details><summary>{title}</summary>", ""]
        for label, resources in (("Added", added), ("Removed", removed)):
            if resources:
                out += [f"{label}:", ""]
                out += [f"- `{resource}`" for resource in resources]
                out.append("")
        for resource, body in diffs:
            out += [f"Changed: `{resource}`", "", "```diff", body, "```", ""]
        out += ["</details>", ""]

    return out


def text(nodes, failed, exported):
    out = headline(nodes, failed) + [""]

    if exported:
        note, kinds = coverage(exported)
        out += [note] + [f"  {name}: {kind}" for name, kind in kinds] + [""]

    if nodes:
        width = max(len(name) for name in nodes)
        out.append(f"  {'NODE':<{width}}  CHANGED  ADDED / REMOVED  DIFFERENCES")
        for name, data in nodes.items():
            out.append(
                f"  {name:<{width}}  {data['node_percentage']:>6.1f}%  "
                f"{data['added_and_removed_resources']:<15}  {data['node_differences']}"
            )
        out.append("")

    for name, error in sorted(failed.items()):
        out += [f"{name} failed to compile:", f"  {str(error).strip()}", ""]

    for names, (added, removed, diffs) in grouped(nodes):
        out.append(", ".join(names))
        out += [f"  added    {resource}" for resource in added]
        out += [f"  removed  {resource}" for resource in removed]
        for resource, body in diffs:
            out.append(f"  changed  {resource}")
            lines = body.splitlines()
            if not body.startswith("@@"):
                # A parameter diff: the unchanged parameters around it are not needed here.
                lines = [f"{line[0]} {line[1:].strip()}" for line in lines if line[:1] in ("+", "-")]
            out += [f"    {line}" for line in lines]
        out.append("")

    return out


def main():
    args = sys.argv[1:]
    render = markdown
    if args and args[0] == "--text":
        render = text
        args = args[1:]

    try:
        with open(args[0], encoding="utf-8") as handle:
            report = json.load(handle)
    except (IndexError, OSError, ValueError):
        print("No catalog diff report was produced. See the output above or the job log.")
        return 1

    nodes = node_reports(report)
    failed = report.get("pull_output", {}).get("failed_nodes", {})
    exported = exported_nodes(args[0])
    # Catalog Diff only records failures from the new environment. A node that fails
    # in the old one is left out of the report altogether.
    for name in exported.keys() - nodes.keys() - failed.keys():
        failed[name] = "Not in the report. Its catalog from the base branch probably failed to compile."
    print("\n".join(render(nodes, failed, exported)).rstrip())
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
