// Reading a finding's evidence for display. The evidence is free-form JSON
// written by a lens, so every field is checked for its type before it is used:
// a missing or mistyped field renders as absent, never as `undefined` text.

export interface Proof {
  observation: string | null
  expected: string | null
  actual: string | null
  steps: string[]
  test: string | null
  testName: string | null
  executed: boolean
  reproduced: boolean
  counterargument: string | null
  reasoning: string | null
  uncertainty: string[]
  survived: boolean | null
  confidence: number | null
  costUsd: number | null
  summary: string | null
}

type Obj = Record<string, unknown>

function obj(value: unknown): Obj {
  return value && typeof value === 'object' && !Array.isArray(value) ? (value as Obj) : {}
}

function str(value: unknown): string | null {
  return typeof value === 'string' && value.trim() ? value : null
}

function num(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null
}

function strs(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((v): v is string => typeof v === 'string') : []
}

export function readProof(evidence: unknown): Proof {
  const root = obj(evidence)
  const data = obj(root.data)
  const repro = obj(data.reproduction)
  const payload = obj(repro.payload)
  const artifact = obj(payload.artifact)
  const falsify = obj(data.falsify)

  // A stage that ran but could not measure its cost makes the total unknown:
  // summing only the measured ones would understate it with no warning.
  const stages = [data.hunt_provenance, repro.provenance, falsify.provenance].filter(
    (p) => p !== undefined && p !== null,
  )
  const costs = stages.map((p) => num(obj(p).cost_usd))
  const measured = costs.every((c) => c !== null)

  return {
    observation: str(data.observation),
    expected: str(payload.expected),
    actual: str(payload.actual),
    steps: strs(payload.steps),
    test: str(artifact.content),
    testName: str(artifact.path_hint),
    executed: repro.executed === true,
    reproduced: repro.reproduced === true,
    counterargument: str(falsify.strongest_counterargument),
    reasoning: str(falsify.reasoning),
    uncertainty: strs(falsify.remaining_uncertainty),
    survived: typeof falsify.confirmed === 'boolean' ? falsify.confirmed : null,
    confidence: num(data.model_confidence),
    costUsd: costs.length && measured ? costs.reduce((a: number, b) => a + (b ?? 0), 0) : null,
    summary: str(root.summary),
  }
}

export function money(usd: number | null): string {
  if (usd === null) return 'unmeasured'
  return usd < 0.01 ? `$${usd.toFixed(4)}` : `$${usd.toFixed(3)}`
}
