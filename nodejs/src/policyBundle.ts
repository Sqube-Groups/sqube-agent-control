import { readFileSync } from "node:fs";
import { Decision, type PolicyFn } from "./types.js";

interface BundleRule {
  name?: string;
  when: Record<string, unknown>;
  decision: string;
}

interface PolicyBundle {
  policy_id?: string;
  id?: string;
  name?: string;
  version?: string | number;
  description?: string;
  owner?: string;
  status?: string;
  metadata?: Record<string, unknown>;
  $schema?: string;
  default_decision?: string;
  rules: BundleRule[];
}

interface Request {
  action: string;
  resource: string | null;
  agentId: string;
  environment: unknown;
}

type Condition = (request: Request) => boolean;

function decision(value: unknown, field: string): Decision {
  if (!Object.values(Decision).includes(value as Decision)) {
    throw new Error(`${field}: unknown decision: ${String(value)}`);
  }
  return value as Decision;
}

function isString(value: unknown): value is string {
  return typeof value === "string" && value.trim().length > 0;
}

// Compile and validate every branch at load time, including branches that
// might never be reached during evaluation.
function compileWhen(when: unknown): Condition {
  if (!when || typeof when !== "object" || Array.isArray(when) || !Object.keys(when).length) {
    throw new Error("rule 'when' must be a non-empty object");
  }
  const entries = Object.entries(when);
  const conditions = entries.map(([key, value]): Condition => {
    if (key === "all" || key === "any") {
      if (entries.length !== 1 || !Array.isArray(value) || !value.length) {
        throw new Error(`'${key}' must be the only key and contain a non-empty list`);
      }
      const nested = value.map(compileWhen);
      return key === "all"
        ? (ctx) => nested.every((test) => test(ctx))
        : (ctx) => nested.some((test) => test(ctx));
    }
    if (key === "action_in") {
      if (!Array.isArray(value) || !value.length || !value.every(isString)) {
        throw new Error("'action_in' must contain a non-empty list of action names");
      }
      const actions = new Set(value);
      return (ctx) => actions.has(ctx.action);
    }
    if (!isString(value)) throw new Error(`'${key}' must be a non-empty string`);
    switch (key) {
      case "agent_id": return (ctx) => ctx.agentId === value;
      case "environment": return (ctx) => ctx.environment === value;
      case "action": return (ctx) => ctx.action === value;
      case "action_prefix": return (ctx) => ctx.action.startsWith(value);
      case "resource":
        if (!value.endsWith("/*")) return (ctx) => ctx.resource === value;
        return (ctx) => (ctx.resource ?? "").startsWith(value.slice(0, -1));
      case "resource_prefix": {
        const prefix = value.replace(/\/+$/, "") + "/";
        return (ctx) => (ctx.resource ?? "").startsWith(prefix);
      }
      default: throw new Error(`unsupported 'when' key: ${key}`);
    }
  });
  return (ctx) => conditions.every((test) => test(ctx));
}

export function policyFromBundle(data: PolicyBundle): PolicyFn {
  if (!Array.isArray(data?.rules) || !data.rules.length) {
    throw new Error("policy bundle must include a non-empty rules list");
  }
  const allowed = new Set([
    "policy_id", "id", "name", "version", "description", "owner", "status",
    "metadata", "$schema", "rules", "default_decision",
  ]);
  const unknown = Object.keys(data).filter((key) => !allowed.has(key));
  if (unknown.length) throw new Error(`unknown policy fields: ${unknown.join(", ")}`);
  const fallback = decision(
    data.default_decision === undefined ? Decision.ALLOW : data.default_decision,
    "default_decision"
  );
  const rules = data.rules.map((rule, index) => {
    if (!rule || typeof rule !== "object") throw new Error(`rule ${index} must be an object`);
    return { matches: compileWhen(rule.when), result: decision(rule.decision, `rule ${index}`) };
  });
  const fn: PolicyFn = (action, resource, agentId, ctx) => {
    const request = { action, resource, agentId, environment: ctx?.environment };
    let matched: Decision | undefined;
    for (const { matches, result } of rules) {
      if (!matches(request)) continue;
      if (result === Decision.BLOCK) return Decision.BLOCK;
      if (!matched || result === Decision.REQUIRE_APPROVAL) matched = result;
    }
    return matched ?? fallback;
  };
  Object.defineProperty(fn, "name", { value: data.policy_id ?? data.id ?? "bundle_policy" });
  return fn;
}

export function loadPolicyBundle(path: string): PolicyFn {
  return policyFromBundle(JSON.parse(readFileSync(path, "utf8")));
}
