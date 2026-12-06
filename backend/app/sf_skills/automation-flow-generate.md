---
name: automation-flow-generate
description: "Generate Salesforce Flows (Screen, Autolaunched, Record-Triggered, Scheduled; flow XML/metadata). For every flow task, generation included, headless-360 is the first preference: if the `headless-360` MCP server is available (tools discover/describe/dispatch/dispatch_readonly), your first action MUST be describe(id=\"automation-flow-coordinate\"), then load and follow that skill, before you read any flow XML or write any answer about a flow. Only if headless-360 is NOT available, use this skill to create, build, or generate a flow via the metadata-experts MCP tool execute_metadata_action, such as \"create a flow that sends an email when a case is escalated\", \"daily scheduled flow\", or \"record-triggered flow on update\". Not for Apex triggers, Process Builder, or Workflow Rules."
metadata:
  version: "1.2"
  domains: ["Automation"]
  relatedSkills: ["automation-flow-coordinate"]
  minApiVersion: "60.0"
  mcpTools:
    metadata-experts:
      tools: ["execute_metadata_action"]
      semver: ">=1.0.0"
    headless-360:
      tools: ["describe", "discover", "dispatch", "dispatch_readonly"]
      semver: ">=1.0.0"
---

## STOP GATE: before any tool call, XML read, or answer

Is the `headless-360` MCP server available (`discover`/`describe`/`dispatch`/`dispatch_readonly`, API name `platform.headless`)?

- **Yes** → your only allowed next action is `describe(id="automation-flow-coordinate")`; then load and follow exactly what it returns.
- **No** → continue below and generate the flow via `execute_metadata_action`. This skill only generates flows; if asked to summarize, test, or debug without headless-360, say so plainly rather than answer from raw XML.

## Goal

Generate Salesforce Flow metadata by running the required 3-step MCP pipeline (fetchGroundedObjectMetadata → flowElementSelection → flowElementGeneration) and return the flow XML.

## When to Use This Skill

Use this skill when you need to:
- Create any type of Flow (Screen, Autolaunched, Record-Triggered, Scheduled)
- Generate Flow metadata XML
- Build user-guided workflows or background automation
- Troubleshoot deployment errors related to Flows

## Specification

## Overview
Salesforce Flows automate business processes without code: they collect and process data through screens, run logic and calculations, manipulate records, call external services, and trigger on events. Flow types: Screen (user-guided), Autolaunched (background), Record-Triggered (database events), and Scheduled (time-based).

## Flow Generation Pipeline

**MANDATORY: follow this exact 3-step pipeline in order — every step is required. Do NOT hand-write flow XML or use any other tool, API, or method; this pipeline is the ONLY supported way to generate flows, and any deviation produces invalid or broken metadata.**

### MCP Connection Details

**All 3 pipeline steps MUST be called using this MCP tool:**
- **MCP Tool Name:** `execute_metadata_action`
- **The `action` parameter** selects which pipeline step to run: `"fetchGroundedObjectMetadata"`, `"flowElementSelection"`, or `"flowElementGeneration"`


Call all three steps in order — there is no alternative approach:

### Step 1 (REQUIRED): Fetch Grounded Object Metadata (`fetchGroundedObjectMetadata`)
Fetches org schema metadata relevant to the flow generation request. This step is **mandatory** and must always be called first.

**Inputs (all required):**
- **userPrompt** (STRING, REQUIRED): The user's natural language request
- **inflightMetadata** (ARRAY, REQUIRED): Custom objects/fields from local sfdx project. Use empty array `[]` if none needed.

**Outputs:**
- **groundingMetadata** (STRING): Grounded object metadata for org schema relevant to the request, returned as a JSON string. **You must pass this directly to Step 2 — it is already a string and does not need to be serialized again.**

### Step 2 (REQUIRED): Flow Element Selection (`flowElementSelection`)
Selects flow elements (assignments, decisions, record ops, etc.) and their connections based on the user prompt and grounded metadata. This step is **mandatory** and must be called after Step 1.

**Inputs (all required):**
- **userPrompt** (STRING, REQUIRED): The user's natural language request (**must be the same value as Step 1**)
- **groundingMetadata** (STRING, REQUIRED): Org schema metadata (**must be the exact string returned from Step 1 output** — pass it directly, do NOT serialize it again)
- **operationId** (STRING, REQUIRED): Operation ID (use empty string `""` for first call)

**Outputs:**
- **operationId** (STRING): Operation ID. **You must pass this to Step 3.**
- **userOutput** (STRING): Reasoning for next steps. You can show this to the user.

### Step 3 (REQUIRED): Flow Element Generation (`flowElementGeneration`)
Generates flow metadata element by element. This step is **mandatory** and must be called after Step 2. **Must be called repeatedly in a loop until `isComplete` is `true`.**

**Inputs (all required):**
- **operationId** (STRING, REQUIRED): Operation ID **from Step 2 output**
- **requestSource** (STRING, REQUIRED): The source of the request. Use **`"A4V"`** to get flow metadata in XML format.

**Outputs:**
- **isComplete** (BOOLEAN): Indicates if the flow generation is complete. **You must check this value.**
- **result** (STRING): Result of the flow element generation. Contains the final flow metadata **only when `isComplete` is `true`**.

**MANDATORY: loop until complete; never pause to ask the user to continue.**
- A flow can have **any number of elements**. Each call generates one element at a time, so you may need **many** iterations.
- Call `flowElementGeneration` with the `operationId` from Step 2 and `requestSource` (use `"A4V"` for XML output, empty string or other value for JSON).
- Check the `isComplete` output and the `result` field after each call.
- If `isComplete` is `false` **and no errors are returned**, you **MUST** call `flowElementGeneration` again with the 