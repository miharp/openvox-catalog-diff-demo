# Catalog diff demo

A small OpenVox control repo that shows which nodes a pull request would change, and how.
Each pull request gets a comment listing the nodes whose catalogs differ from the base branch,
with the resource and file content differences for each. Pull requests from forks get the same
report as a job summary.

It uses [Catalog Diff](https://github.com/voxpupuli/puppet-catalog_diff) against a throwaway
OpenVox server and OpenVoxDB that live only for the length of the job, so it runs on
GitHub-hosted runners and needs no access to real infrastructure.

## How it works

Everything is under `catalog-diff/`. The workflow in `.github/workflows/catalog-diff.yml` is
the GitHub-specific part and does three things: check out the repository with history, run
`catalog-diff/run.sh`, and post what `catalog-diff/summary.py` makes of the report.

`catalog-diff/run.sh BASE_REF HEAD_REF` does the following:

1. Deploys `BASE_REF` as the `production` environment and `HEAD_REF` as the `change` environment,
   with `git archive`.
2. Starts an OpenVox server, OpenVoxDB, and PostgreSQL from the
   [OpenVox container images](https://github.com/OpenVoxProject?q=container), based on the
   [CRAFTY minimal stack](https://github.com/voxpupuli/crafty/tree/main/openvox/minimal), and
   one agent container for each directory under `catalog-diff/nodes/`.
3. Installs the modules in each environment's `Puppetfile` with the r10k in the server image.
4. Runs each agent once in noop mode. Each one requests a `pp_role` certificate extension from
   its `csr_attributes.yaml`, and `manifests/site.pp` includes the matching role. The run
   changes nothing in the container, but records the node's facts in OpenVoxDB.
5. Enrolls a separate `catalog-diff` node and runs `puppet catalog diff` from it. The server
   compiles every node's catalog twice through its certless catalog API, once from
   `production` and once from `change`, using the facts stored in OpenVoxDB.
6. Tears the stack down, prints a summary, and leaves the JSON report and Catalog Diff's full
   output in `catalog-diff/.work/report/`.

It exits 0 when every catalog compiled, whether or not anything changed, and 1 when one
didn't or the diff itself failed.

`catalog-diff/summary.py REPORT.json` turns the report into the Markdown the workflow posts,
or plain text with `--text`. Nodes that change in the same way are listed together. It exits 1
when any node failed to compile, which is what fails the check.

## A lighter way, with onceover

`.github/workflows/onceover.yml` compares the same two versions without a server or containers,
using [onceover-catalog_diff](https://github.com/miharp/onceover-catalog_diff). It compiles the
roles in `spec/onceover.yaml` with the facts in `spec/factsets/`, and shows the changes on the
page of the workflow run. It skips `site.pp`, so it doesn't test how nodes are classified.

## Try it locally

You need Docker with Compose, and Git.

```console
catalog-diff/run.sh production tune-nginx
```

Set `KEEP=1` to leave the stack running afterwards.

## Use the facts of real nodes

The stand-in agents only have a container's facts. If you can get an export from your
production OpenVoxDB, the diff can compile with the facts of real nodes instead, without any
access to production itself.

Someone who can reach OpenVoxDB runs `catalog-diff/export-facts.rb`. It only reads, and needs
nothing but the Ruby from the agent package. On the OpenVoxDB host itself:

```console
/opt/puppetlabs/puppet/bin/ruby export-facts.rb --output facts
```

From another host, pass `--url https://openvoxdb.example.com:8081` with `--cert`, `--key` and
`--ca`.

It groups the nodes by `pp_role`, operating system and major release, and writes one JSON file
for the first node of each group. `--group-by` changes what tells kinds of node apart,
`--per-group` exports more of each, and `--certname` picks exact nodes.

Then give the directory to `run.sh`, which loads the files into its own OpenVoxDB and starts no
agents:

```console
FACTS_DIR=facts catalog-diff/run.sh production tune-nginx
```

The summary adds what each node stands for and how old the facts are. In CI, fetch the export
in a step before the diff and set `FACTS_DIR` on the step that runs it. This repository's
workflow doesn't do that, and it isn't tested yet.

This was checked against a real server in a lab on 2026-12-17, with a different control repo and
three nodes on AlmaLinux 9, AlmaLinux 10 and Ubuntu 24.04. Compiling on a Mac from their
exported facts gave the same differences as running Catalog Diff against the server itself.
Exporting from a large fleet is not tested.

- **Treat the export as private.** It holds host names, addresses, and whatever your custom
  facts collect. The script leaves out cloud metadata and facts with names like `*password*`
  and `*token*`, and `--exclude` adds more, but it can't recognize a secret under another name.
  Look at the files, keep them out of the repository, and remember that anyone who can change
  the workflow or the scripts in a pull request can read them.
- **Refresh it on a schedule.** A new role or operating system isn't compared until a node
  that has it is in the export.
- **Only facts are exported.** Exported resources and `puppetdb_query` find nothing from other
  nodes.
- **Both branches have to compile.** Catalog Diff leaves a node out of its report when the base
  branch fails to compile. With exported facts that fails the check, including on the pull
  request that fixes it.

## Fit it to your control repo

Copy `catalog-diff/` and the workflow, then change what differs:

- **Nodes.** One directory under `catalog-diff/nodes/` per kind of node, named after the node,
  with the `csr_attributes.yaml` that asks for its role. Add a `facts.yaml` next to it for
  external facts your Hiera hierarchy or classification depends on, such as a datacenter.
- **Classification.** The agents get a certificate with the `pp_role` extension, so `site.pp`,
  `hiera.yaml`, and anything else that works from facts, trusted facts, or the certname
  works as it is. An ENC isn't there.
- **Modules.** A `Puppetfile` is installed with r10k in both environments. Modules from Git
  need the server container to reach them.
- **Secrets.** Nothing in the job can decrypt hiera-eyaml data, so a node that looks up an
  encrypted value fails to compile. See [Encrypted Hiera data](#encrypted-hiera-data).
- **The gate.** Differences are reported, not judged; only a catalog that fails to compile
  fails the check. If you want some differences to block, `summary.py` has the report in hand.

Other CI systems need Docker with Compose, Git, and Python 3 on the runner. The job is: check
out with enough history to reach the base branch, run `catalog-diff/run.sh BASE HEAD`, then
run `summary.py` on `catalog-diff/.work/report/report.json` and put the result where your
system shows it. The comment step in the workflow is the only GitHub-specific line.

### Encrypted Hiera data

Don't give the job your real eyaml key. Use a throwaway key pair and dummy values instead:

1. Create the key pair where the server container can read it:

   ```console
   cd catalog-diff/server-entrypoint.d
   eyaml createkeys --pkcs7-private-key=private_key.pkcs7.pem --pkcs7-public-key=public_key.pkcs7.pem
   chmod 644 private_key.pkcs7.pem
   ```

2. Add an executable `catalog-diff/server-entrypoint.d/30-eyaml-keys.sh`, which installs the
   keys where your `hiera.yaml` expects them:

   ```bash
   #!/bin/bash
   set -e
   install -d /etc/puppetlabs/eyaml/keys
   install -m 0644 /container-custom-entrypoint.d/*.pkcs7.pem /etc/puppetlabs/eyaml/keys/
   ```

3. Encrypt a dummy value, and put it in place of every encrypted value in both refs you compare:

   ```console
   eyaml encrypt -o string --pkcs7-public-key=public_key.pkcs7.pem -s dummy
   ```

`run.sh` doesn't do the third step for you. In the lab test it was done by hand, on scratch
branches. A change to a secret's value doesn't show in the diff.

## Server setup the diff depends on

The scripts in `catalog-diff/server-entrypoint.d/` and the settings in
`catalog-diff/compose.yaml` configure what Catalog Diff needs. A real server needs the same things:

- An `auth.conf` rule that lets the `catalog-diff` certificate use the certless catalog API
  (`/puppet/v4/catalog`).
- The `catalog-diff` certificate on the OpenVoxDB certificate allowlist, if you use one.
- OpenVoxDB as the server's facts terminus in `routes.yaml`. The certless API reads each node's
  trusted facts from there. The server image doesn't set this up yet
  ([container-openvoxserver#234](https://github.com/OpenVoxProject/container-openvoxserver/issues/234)).
- `openvoxdb-termini` and a `puppetdb.conf` on the node that runs the diff.

## What it can't show

Unless you use exported facts, the agents are stand-ins. They have your roles and whatever
`facts.yaml` gives them, but their core facts are a container's: a change that depends on a
real node's operating system, hardware, or network won't show, and a change that works on one
operating system and breaks on another shows once. For that, use the facts of real nodes, or
run it against your servers.

## Use it against your own servers

The same command runs against a real server from a machine inside your network, such as a
self-hosted runner. The nodes are then your real ones, with their own facts.

I ran it that way in a lab on 2026-11-06: OpenVox Server and OpenVoxDB 8.18.0, three nodes on
AlmaLinux 9, AlmaLinux 10 and Ubuntu 24.04, and the diff run by hand from one of the agents.
Registering that machine as a GitHub runner and driving it from a workflow is not tested yet.

The OpenVox docs' [Impact Analysis](https://docs.openvoxproject.org/ecosystem/latest/devkit/impact_analysis.html)
page covers the `auth.conf` rule and the OpenVoxDB allowlist. Until the rule is there the
server answers `403 Forbidden request: /puppet/v4/catalog`. The rest is below.

### On the server

- OpenVoxDB has to be the facts terminus in `routes.yaml`. A server connected to OpenVoxDB with
  the `openvoxdb` module already has that.
- The branch under test has to be deployed as an environment. r10k does that for every branch
  of a control repo; the job has to run after that deploy, or trigger it.

### On the runner

- The `openvox-agent` and `openvoxdb-termini` packages, and network access to the server on 8140
  and to OpenVoxDB on 8081.
- An unprivileged user with a certificate of its own. Never run the agent under that name, so
  it does not become a node:

  ```console
  puppet ssl bootstrap --certname catalog-diff --server puppet.example.com
  ```

- A `puppetdb.conf` in that user's confdir (`puppet config print confdir`):

  ```ini
  [main]
  server_urls = https://puppet.example.com:8081
  ```

- The module: `puppet module install puppet-catalog_diff`.

### The diff

```console
puppet catalog diff \
  puppet.example.com:8140/production puppet.example.com:8140/my_branch \
  --certname catalog-diff --filter_old_env --certless \
  --show_resource_diff --content_diff \
  --output_report report.json
catalog-diff/summary.py --text report.json
```

What the lab run showed:

- One version bump in Hiera came out as a different package version on each operating system
  (`-1.el9`, `-1.el10`, `-1+ubuntu24.04`), and as an extra changed resource on Ubuntu only.
- It only reads. The nodes' stored catalogs, facts and trusted facts were the same before and
  after, and the runner's certificate did not show up as a node.
- Compile both catalogs, as the command above does. With `--old_catalog_from_puppetdb` the old
  catalog is the one the node last received, but OpenVoxDB stores it without Sensitive values,
  so every resource that has one is reported as changed: 10 of them across three nodes here.
- Three nodes, six compiles, took 22 seconds.

Catalog Diff only looks at nodes whose `kernel` fact is `Linux` unless you pass `--fact_search`
or `--node_list`, and `--threads` sets how many catalogs it asks for at once. See its
[README](https://github.com/voxpupuli/puppet-catalog_diff#usage).

Only use self-hosted runners on private repositories. On a public one, a pull request from a
fork can run code on the runner, which holds a certificate your server trusts.
