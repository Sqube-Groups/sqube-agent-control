import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { test } from "node:test";
import { Decision } from "./types.js";
import { loadPolicyBundle, policyFromBundle } from "./policyBundle.js";

const bundlePath = path.join(
  path.dirname(fileURLToPath(import.meta.url)),
  "../../tests/fixtures/policies/org_default.json"
);

test("org_default bundle matches contract decisions", () => {
  const policy = loadPolicyBundle(bundlePath);
  assert.equal(policy("file.read", "file:/tmp/x", "bot"), Decision.ALLOW);
  assert.equal(policy("admin_delete", null, "bot"), Decision.BLOCK);
  assert.equal(policy("send_email", "user@example.com", "bot"), Decision.REQUIRE_APPROVAL);
});

const example = new URL("../../examples/policies/support.json", import.meta.url);

test("Python and Node agree on all support policy cases", () => {
  const policy = loadPolicyBundle(fileURLToPath(example));
  const cases = JSON.parse(readFileSync(new URL("support.cases.json", example), "utf8"));
  for (const row of cases) {
    const actual = policy(row.action, row.resource ?? null, row.agent_id ?? "default", {
      environment: row.environment,
    });
    assert.equal(actual, row.expect, row.name);
  }
});

test("fallback only applies to unmatched actions", () => {
  const rules = [{ when: { action: "read" }, decision: "ALLOW" }];
  const policy = policyFromBundle({ rules, default_decision: "REQUIRE_APPROVAL" });
  assert.equal(policy("read", null, "a"), Decision.ALLOW);
  assert.equal(policy("other", null, "a"), Decision.REQUIRE_APPROVAL);
  assert.equal(policyFromBundle({ rules })("other", null, "a"), Decision.ALLOW);
});

test("invalid decisions and conditions are rejected at load time", () => {
  const rules = [{ when: { action: "read" }, decision: "ALLOW" }];
  const typo = { rules, default_decison: "BLOCK" };
  assert.throws(() => policyFromBundle(typo), /unknown policy fields/);
  assert.throws(() => policyFromBundle({ rules, default_decision: "BLOK" }));
  assert.throws(() => policyFromBundle({ rules: [{ when: { action: "a" }, decision: "YES" }] }));
  for (const when of [
    {}, { action: "read", agnt_id: "support" }, { all: [] }, { action_in: "read" },
    { any: [{ action: "read" }, {}] }, { action_prefix: "" },
    { all: [{ action: "read" }], agent_id: "support" },
  ]) {
    assert.throws(() => policyFromBundle({ rules: [{ when, decision: "ALLOW" }] }));
  }
});
