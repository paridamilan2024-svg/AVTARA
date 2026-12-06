---
name: platform-metadata-discovery-get
description: "Find existing Salesforce metadata and explain org configuration. Use for questions about objects, fields, picklist values, relationships, permissions, and automation, and before creating metadata or writing code against it. Chooses a verified org and a suitable discovery, query, inventory, or retrieval route. DO NOT TRIGGER for whole-org overviews, org comparison, or drift (use dx-org-analyze), metadata file structure or XML shape (platform-metadata-api-context-get), or Data Cloud DLO and DMO schema (data360-code-extension-generate)."
metadata:
  relatedSkills:
  - data360-code-extension-generate
  - dx-org-analyze
  - platform-metadata-api-context-get
  - platform-metadata-grounding-get
  - platform-metadata-retrieve
  version: "1.3"
  domains:
  - "Platform"
  cliTools:
  - tool:
    - "sf"
    semver: ">=2.0.0"
  mcpTools:
    metadata-grounding:
      tools:
      - "search_metadata"
      - "query_metadata"
      - "describe_metadata"
      semver: ">=1.0.0"
    headless-360:
      tools:
      - "describe"
      - "dispatch"
      - "dispatch_readonly"
      semver: ">=1.0.0"
id: "platform-metadata-discovery-get"
---

# Salesforce Metadata Discovery

Before you create metadata, change it, or write code that references it, know what already exists in the org. This skill picks the tool for each question. Metadata grounding finds metadata by meaning when you do not know its name. It needs Salesforce Catalog and a connected grounding server, and many orgs and setups have neither. Every other route works with the `sf` CLI alone.

Before calling any metadata grounding operation, load `platform-metadata-grounding-get` if it has not already been loaded in this conversation. This applies to exact-name lookups, configuration queries, semantic searches, and fallback to grounding after another route fails. Choosing grounding is a separate decision from choosing this discovery skill; do not call its tools using only the routing table below. If the skill cannot be loaded, explain that and choose another supported route.

Skip discovery when the request only changes local files and adds no new references to org metadata.

## Check What You Have

Establish the target and available routes once per session; revisit them when the target changes.

1. **Target org.** Use the org explicitly selected by the user or supplied by the host, workspace, or authenticated tool connection. An explicit user target takes precedence over defaults and other connections. A CLI default alone does not establish which org the user intends. Do not run an unqualified `sf org display` or ask for CLI login as a prerequisite to using an already connected MCP.
2. **Available tools.** A working authenticated Metadata Grounding MCP or Salesforce MCP can answer supported questions without local CLI authorization. Discover the tools actually available. Before the first grounding operation on either server, load `platform-metadata-grounding-get` if it is available, including when discovery was entered through another skill. Its related-skill listing alone does not load its instructions. If loading fails, report the limitation and use another supported route; do not pretend the skill loaded.
3. **CLI when needed.** Use an explicit target with each CLI command: `--target-org <confirmed-alias-or-username>`. Confirm that target's identity before combining its results with another connection. If the host has not provided a target, or connections disagree, ask which org to use before making CLI calls. Do not choose a default org or log into a different org to make a lookup work.
4. **One org.** Grounding identifiers begin with the org id; use returned identifiers unchanged. If combining tools, compare the authenticated org identities, rather than comparing an MCP connection against an unrelated CLI default. A local authentication failure says nothing about whether grounding is available. Use another connected route only when it is known to target the intended org.

## Route by Intent

| Intent | Use | If that is not available |
|---|---|---|
| Find metadata by meaning, check a name you are guessing, or check for something to reuse | Metadata grounding search. Load `platform-metadata-grounding-get`, which picks the server. | Name and label fallback, below. Notify. |
| Explain how something is configured, or who can access it | Metadata grounding query after loading `platform-metadata-grounding-get` | Scoped SOQL on `EntityParticle`, `FieldPermissions`, `ObjectPermissions`, or Tooling `ValidationRule`. Notify. |
| Check names, types, or picklist values you know. Every field on one object. Data records | Scoped SOQL on a confirmed, authenticated CLI target. If CLI access is unavailable, use a connected same-org grounding query or the Salesforce MCP; load the grounding skill before grounding calls. If a scoped lookup returns nothing, search by meaning. | See the note below the table. |
| Full shape of one object, including relationships | `sf sobject describe --sobject <Type>`, only when you need all of it. It is very large. | Same |
| Every object in the org | `sf sobject list --sobject all` or `--sobject custom` | Same |
| Every member of a type, or a count ("all flows", "how many flows") | `sf org list metadata --metadata-type <Type>` | Same |
| Source to edit or deploy, including changes to existing metadata | Load `platform-metadata-retrieve`. Grounding never returns source. | Tell the user this needs the `sf` CLI. |
| Metadata you are already editing locally | Local files | |
| Compare orgs, find drift, or an overview of a whole org when the user asks for one | `dx-org-analyze`. It takes minutes and returns names and counts. | Tell the user this needs the `sf` CLI. |
| Where is this used, what depends on it, what breaks if I change it, or is it safe to delete | Comprehensive analysis is not available yet. State that boundary before offering explicitly labeled partial checks. | |

